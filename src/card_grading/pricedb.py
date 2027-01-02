"""Local SQLite price and checklist database, plus SportsCardsPro / PriceCharting CSV & API importers.

A library stores its indexed price guide and set checklists in ``<library>/prices.db``.
Legacy lists are imported once. Database writes retain the historical 'csv'
origin for the owner's local lists so quote precedence and provenance remain
compatible. Only the optional spreadsheet mirror watches for later edits.

SportsCardsPro / PriceCharting column mapping for sports cards (used by both CSV downloads
and the REST API, where CSV values are in dollars and API values are in integer cents):

- ``loose-price`` (or ``ungraded-price``)   -> ``price_ungraded``
- ``grade-N-price`` (or ``psa-N-price``)    -> ``price_psaN`` (Grades 1 through 6)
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
import itertools
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path

from card_grading import catalogue, miscut
from card_grading.capture import CATALOGUE_FILE, catalogue_exists, catalogue_lock, read_catalogue
from card_grading.identify import _words

DB_FILE = "prices.db"
DB_TRANSIENT_SUFFIXES = ("-wal", "-shm", "-journal")
GUIDE_FILE = "price_guide.csv"
CHECKLIST_FILE = "checklist.csv"

GRADED_FIELDS = {n: f"price_psa{n}" for n in range(10, 0, -1)}
PRICE_FIELDS = ("price_ungraded", *reversed(GRADED_FIELDS.values()))
PRICE_LABELS = {"price_ungraded": "ungraded", **{col: f"PSA {n}" for n, col in GRADED_FIELDS.items()}}
PRICE_COLUMNS = [*PRICE_FIELDS, "price_dearest", "price_product", "price_note", "priced_at", "price_binding"]
GUIDE_KEY_COLUMNS = ["year", "brand", "card_number"]
# Keep all legacy CSV fields in place. Older exports simply omit the final five columns.
GUIDE_COLUMNS = [*GUIDE_KEY_COLUMNS, "player", "price_ungraded",
                 *(GRADED_FIELDS[g] for g in range(6, 11)), "source", "as_of",
                 *(GRADED_FIELDS[g] for g in range(1, 6))]
# Use the same ordered fields for every import and query, including migrated databases
# whose physical columns may be in a different order.
_GUIDE_FIELDS = ", ".join(GUIDE_COLUMNS)
_HAS_PRICE = " OR ".join(f"{field} != ''" for field in PRICE_FIELDS)
_INSERT_COLUMNS = [*GUIDE_COLUMNS, "brand_key", "number_key", "origin"]
_INSERT_GUIDE = (f"INSERT INTO guide ({', '.join(_INSERT_COLUMNS)}) "
                 f"VALUES ({', '.join(':' + name for name in _INSERT_COLUMNS)})")
CHECKLIST_COLUMNS = [*GUIDE_KEY_COLUMNS, "player", "source", "as_of"]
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
#   Three players #34-174-139 (intact 1980 Topps basketball panel, in printed order)
#   Fingers / Perry #A (lettered 1984 Donruss card)
#   Paul Molitor #305.3 (1996 Pinnacle .300 Series)
LIST_LINE = re.compile(
    r"(?P<name>[^\[]+?)\s*(?P<before>(?:\[[^\]]*\]\s*)*)#"
    r"(?P<number>[A-Za-z]{0,3}-?\d+(?:[A-Za-z]|[Mm][Ww])?|\d{1,3}-\d{1,3}-\d{1,3}|\d{1,3}\.\d|[A-Za-z])"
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
    **{f"price_psa{n}": (f"grade-{n}-price", f"psa-{n}-price", f"grade {n}", f"psa {n}", f"price_psa{n}")
       for n in range(1, 7)},
    "price_psa7": ("cib-price", "grade-7-price", "psa-7-price", "grade 7", "psa 7", "price_psa7"),
    "price_psa8": ("new-price", "grade-8-price", "psa-8-price", "grade 8", "psa 8", "price_psa8"),
    "price_psa9": ("graded-price", "grade-9-price", "psa-9-price", "grade 9", "psa 9", "price_psa9"),
    "price_psa10": ("manual-only-price", "psa-10-price", "grade-10-price", "psa 10", "price_psa10"),
}

QUALIFIED_SPORTS = ("football", "basketball", "hockey")
SPORTS = ("baseball", *QUALIFIED_SPORTS)
_SPORT_LABEL = re.compile(r"\b(" + "|".join(SPORTS) + r")\b(?:\s+cards?\b)?", re.I)
_SEASON = re.compile(r"\b((?:18|19|20)\d\d)(?:[-–/](\d\d(?:\d\d)?))?\b")

# Other categories to skip when importing a full multi-category PriceCharting CSV dump
_OTHER_CATEGORIES = (
    "soccer", "racing", "golf", "wrestling", "ufc", "mma",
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
CREATE INDEX IF NOT EXISTS idx_checklist_year_number ON checklist (year, number_key);

CREATE TABLE IF NOT EXISTS guide (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    year TEXT NOT NULL,
    brand_key TEXT NOT NULL,
    number_key TEXT NOT NULL,
    brand TEXT NOT NULL,
    card_number TEXT NOT NULL,
    player TEXT NOT NULL,
    price_ungraded TEXT NOT NULL DEFAULT '',
    price_psa1 TEXT NOT NULL DEFAULT '',
    price_psa2 TEXT NOT NULL DEFAULT '',
    price_psa3 TEXT NOT NULL DEFAULT '',
    price_psa4 TEXT NOT NULL DEFAULT '',
    price_psa5 TEXT NOT NULL DEFAULT '',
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
CREATE INDEX IF NOT EXISTS idx_guide_number ON guide (number_key);
CREATE INDEX IF NOT EXISTS idx_guide_year_number ON guide (year, number_key);
"""


class PriceDbError(Exception):
    """The price database could not be read, synced, or updated."""


_REGIONAL_TOPPS = {"toppsbasketball": 110, "toppshockey": 132}


def set_number(year: str, brand_key: str, number: str, variation: str = "") -> str:
    """Keep series and region letters, even when two guides punctuate them differently."""
    if brand_key in {"fleerupdate", "collectorschoiceupdate"} and (match := re.fullmatch(r"[Uu][- ]?(\d+)", number)):
        return "U-" + match[1]
    if year == "1981" and brand_key in _REGIONAL_TOPPS:
        printed = number.upper().replace("MW", "M")
        if printed.isdigit() and variation in {"EAST", "WEST", "MIDWEST", "MID-WEST"}:
            printed = variation[0] + printed
        match = re.fullmatch(r"([EMW])[- ]?(\d{2,3})|(\d{2,3})[- ]?([EMW])", printed)
        if match:
            region, digits = match[1] or match[4], match[2] or match[3]
            if (brand_key == "toppsbasketball" or region != "M") and 67 <= int(digits) <= _REGIONAL_TOPPS[brand_key]:
                return region + digits
    return number


def import_number(year: str, brand_key: str, card: dict) -> str:
    """Stop before replacing a guide if regional cards would collapse onto one number."""
    number = set_number(year, brand_key, card["card_number"], card["variation"])
    if (year == "1981" and brand_key in _REGIONAL_TOPPS and number.isdigit()
            and 67 <= int(number) <= _REGIONAL_TOPPS[brand_key]):
        raise PriceDbError(f"1981 Topps #{number} needs its region, for example E{number} or W{number}")
    return number


@lru_cache(maxsize=1024)
def _brand_key(brand: str) -> str:
    return "".join(re.findall(r"[a-z0-9]+", brand.lower()))


def number_key(year: str, brand_key: str, number: str) -> str:
    """Normalize a printed number using its set's regional and series rules."""
    if number.isdecimal():  # Plain digits carry no region or series marker. Preserve leading zeros.
        return number
    return set_number(year, brand_key, number.strip().lstrip("#")).lower()


def card_key(row: dict) -> tuple[str, str, str]:
    """Normalized ``(year, brand_key, number_key)`` lookup key for a card."""
    year = (row.get("year") or "").strip()
    maker = _brand_key(row.get("brand") or "")
    return year, maker, number_key(year, maker, row.get("card_number") or "")


@lru_cache(maxsize=2048)
def parse_amount(text: str, allow_zero: bool = True) -> str:
    """Format a dollar amount as ``12.50``, or empty when blank/invalid."""
    if not text:
        return ""
    text = text.strip().lstrip("$").strip()
    if re.fullmatch(r"(\d+|\d{1,3}(\.\d{3})+),\d{1,2}", text):   # decimal comma: 12,50 and 1.234,50
        text = text.replace(".", "").replace(",", ".")
    try:
        amount = float(text.replace(",", ""))
    except ValueError:
        return ""
    if not (0 <= amount < 1e9):
        return ""
    shown = f"{amount:.2f}"
    return shown if allow_zero or shown not in ("0.00", "-0.00") else ""


def grade9_multiple(entries: list[dict]) -> float | None:
    """What a card of a set usually sells for in grade 9, as a multiple of its ungraded price.

    It is the middle (median) of that multiple over the lines of the set that have both prices;
    ``None`` when fewer than ``GRADE9_MIN_LINES`` of them do.
    """
    multiples = []
    for entry in entries:
        if not entry.get("price_psa9") or not entry.get("price_ungraded"):
            continue
        ungraded = float(parse_amount(entry["price_ungraded"]) or 0)
        grade9 = float(parse_amount(entry["price_psa9"]) or 0)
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


def season_year(season: str) -> str:
    """Index a split season by its start year. Refuse unrelated year ranges."""
    match = _SEASON.fullmatch(season.strip())
    if not match:
        return ""
    start, end = match.groups()
    return start if not end or str(int(start) + 1).endswith(end) else ""


def sport_brand(brand: str, sport: str) -> str:
    """Keep the maker first for OCR and the bare maker for existing baseball sets."""
    if any(label.lower() != sport for label in _SPORT_LABEL.findall(brand)):
        return ""
    name = " ".join(_SPORT_LABEL.sub(" ", brand).split()).strip(" -/").upper()
    key = re.sub(r"[^A-Z]", "", name)
    if sport in {"baseball", "hockey"} and key in {"OPC", "OPEECHEE"}:
        name = "O-PEE-CHEE"
    elif sport == "basketball" and key in {"HOOPS", "NBAHOOPS"}:
        name = "NBA HOOPS"
    return f"{name} {sport.upper()}" if name and sport != "baseball" else name


def parse_console_name(console_name: str, genre: str = "", sport: str = "baseball") -> tuple[str, str] | None:
    """Parse a PriceCharting/SportsCardsPro ``console-name`` into ``(year, BRAND)``, or None to skip.

    Examples:
        ``"Baseball Cards 1981 Fleer"`` -> ``("1981", "FLEER")``
        ``"Baseball Cards 1975 Topps Mini"`` -> ``("1975", "TOPPS MINI")``
        ``"1989 Upper Deck Baseball"`` -> ``("1989", "UPPER DECK")``
        ``"1981 Fleer"`` -> ``("1981", "FLEER")``
        ``"Football Cards 1976 Topps"`` with sport="football" -> ``("1976", "TOPPS FOOTBALL")``
    """
    raw = " ".join(console_name.split())
    if not raw:
        return None
    lower = raw.lower()
    genre_lower = genre.strip().lower()
    sport_lower = (sport or "").strip().lower()

    labels = {s.lower() for s in _SPORT_LABEL.findall(f"{raw} {genre}")}
    if len(labels) > 1:
        return None
    if sport_lower and sport_lower != "all":
        if labels and sport_lower not in labels:
            return None
        if genre_lower:
            if sport_lower not in genre_lower and not (
                "sports" in genre_lower and sport_lower in lower
            ):
                return None
        for other in _OTHER_CATEGORIES:
            if other != sport_lower and re.search(rf"\b{re.escape(other)}\b", lower):
                return None

    # Strip leading/trailing sport label ("Baseball Cards 1981 Fleer", "1981 Fleer Baseball")
    cleaned = re.sub(r"^(?:baseball|sports)\s+cards?\s+", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+(?:baseball|sports)(?:\s+cards?)?$", "", cleaned, flags=re.IGNORECASE).strip()

    year_match = _SEASON.search(cleaned)
    if not year_match or not (year := season_year(year_match[0])):
        return None
    before = cleaned[:year_match.start()].strip(" -/")
    after = cleaned[year_match.end():].strip(" -/")
    brand = " ".join(part for part in (before, after) if part).upper()
    category = next(iter(labels), sport_lower)
    if category in SPORTS:
        brand = sport_brand(brand, category)
    if not brand:
        return None
    return year, brand


def _file_sig(path: Path) -> str:
    if not path.is_file():
        return ""
    st = path.stat()
    # A replacement can preserve both length and modification time. Include in-place edits as well.
    return f"{st.st_dev}:{st.st_ino}:{st.st_ctime_ns}:{st.st_mtime_ns}:{st.st_size}"


@lru_cache(maxsize=128)
def _csv_digest(path: Path, stamp: str) -> str:
    """Only persist a portable signature. Local file identity guards the cache and import."""
    if not stamp:
        return ""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as error:
        raise PriceDbError(f"{path} cannot be read ({error})") from error
    if _file_sig(path) != stamp:
        raise PriceDbError(f"{path} changed during import. Try again when the file is saved.")
    return digest.hexdigest()


def _init_db(conn: sqlite3.Connection) -> None:
    """Create schema tables and idempotently migrate legacy ``guide`` tables."""
    conn.executescript(_SCHEMA)
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(guide)")}
    missing = [col for col in PRICE_FIELDS if col not in existing]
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


# A single subset caption can describe a numbered card without naming a separate printing.
SUBSET_CAPTIONS = {"(IN ACTION)", "(BOYHOOD PHOTO)", "(ALL TIME ALL STAR)", "(ALL STAR ROOKIE)",
                   "(HIGHLIGHT)", "(TURN BACK THE CLOCK)"}


@lru_cache(maxsize=256)
def _printing_label(text: str) -> tuple[tuple[str, ...], str]:
    """The name, base-printing and alternate-price checks often read the same title in succession."""
    name, opening, rest = text.replace("[", "(").replace("]", ")").partition("(")
    return tuple(_words(name)), " ".join((opening + rest).upper().split())


def printing_label(text: str) -> tuple[list[str], str]:
    """Keep the entire qualification, including any serial numbers, apart from the printed name."""
    words, qualification = _printing_label(text)
    return list(words), qualification


def guide_label(line: dict) -> tuple[list[str], str]:
    """Some cached titles include their own printed number, e.g. "DON MATTINGLY #8 [RC]"."""
    text = line["player"]
    if "#" in text and (number := line.get("card_number")):
        text = re.sub(r"\s+#" + re.escape(number) + r"(?=\s|$)", "", text, count=1, flags=re.I)
    return printing_label(text)


def _printing(line: dict) -> tuple[list[str], str]:
    player, label = guide_label(line)
    return player, re.sub(r"\s*\((?:ROOKIE CARD|RC)\)$", "", label)


def _same_printing(line: dict, other: dict, *, alone: bool) -> bool:
    """Only merge lower grades for the same name and printing, even between single-row imports."""
    (player, label), (other_player, other_label) = _printing(line), _printing(other)
    if not player or player != other_player:
        return False
    if label == other_label:
        return True
    if not alone or (label and other_label) or not has_price(line) or not has_price(other):
        return False
    return subset_caption(player, label or other_label)


def subset_caption(player: list[str], caption: str) -> bool:
    """A descriptive subtitle of a single numbered card, never a printing choice."""
    # The names of the two MVPs can be printed after a season title.
    return caption in SUBSET_CAPTIONS or bool(
        player and player[-1] in ("MVP'S", "MVPS")
        and re.fullmatch(r"\([A-Z]\. [A-Z'-]+ [A-Z]\. [A-Z'-]+\)", caption))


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
    """Return the committed guide version and list ownership without creating or syncing a DB."""
    path = library / DB_FILE
    try:
        identity = path.stat().st_ino
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            meta = dict(conn.execute("SELECT key, value FROM meta"))
        # A database made by an older release has no token until its first write.
        owned = tuple(kind for kind in ("checklist", "guide")
                      if meta.get(kind + "_csv_sig") or meta.get(kind + "_owned"))
        return identity, meta.get("revision") or _file_sig(path), owned
    except (OSError, sqlite3.Error):
        return ()


def signature(library: Path) -> tuple:
    """Include pending first imports and opt-in mirror edits, ignoring dormant spreadsheets."""
    token = revision(library)
    owned = token[2] if token and not catalogue.csv_mirror() else ()
    return ("" if "checklist" in owned else _file_sig(library / CHECKLIST_FILE),
            "" if "guide" in owned else _file_sig(library / GUIDE_FILE), token)


def _get_meta(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else ""


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("""INSERT INTO meta (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value != excluded.value""", (key, value))


def _csv_rows(path: Path, columns: list[str], *, strict: bool = False) -> Iterator[list[str]]:
    """Stream stripped fields in schema order, including legacy and reordered exports."""
    try:
        with path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.reader(stream, strict=strict)
            header = [field.strip() for field in next(reader, [])]
            positions = {name: i for i, name in enumerate(header)}
            if strict and (len(header) != len(positions) or "" in positions):
                raise PriceDbError(f"{path} needs distinct column names.")
            if strict or columns == GUIDE_COLUMNS:
                missing = [name for name in (columns if strict else GUIDE_KEY_COLUMNS) if name not in positions]
                if missing:
                    raise PriceDbError(f"{path} has no column {', '.join(missing)}: its first line has to be "
                                       f"{','.join(columns)}")
            order = [positions.get(name) for name in columns]
            direct = header == columns
            for row in reader:
                if not row:
                    continue
                if strict and len(row) != len(header):
                    raise PriceDbError(f"Incomplete or extra fields on line {reader.line_num} of {path}")
                if direct and len(row) == len(columns):
                    yield list(map(str.strip, row))
                else:
                    yield [row[i].strip() if i is not None and i < len(row) else "" for i in order]
    except (UnicodeDecodeError, csv.Error) as error:
        raise PriceDbError(f"{path} cannot be read ({error}): save it as CSV in UTF-8") from error


def guide_rows(path: Path) -> Iterator[dict]:
    """Read the same guide fields for direct CSV lookups and SQLite imports."""
    for values in _csv_rows(path, GUIDE_COLUMNS):
        yield dict(zip(GUIDE_COLUMNS, values, strict=True))


_SetKey = tuple[str, str]
_CsvEntry = tuple[_SetKey, list[str]]


def _csv_digests(entries: Iterator[_CsvEntry]) -> tuple[dict[_SetKey, str], bool]:
    """Hash rows in file order and detect sets split across multiple groups."""
    hashes = {}
    interleaved = False
    last = None
    for key, row in entries:
        if key not in hashes:
            hashes[key] = hashlib.sha256()
        elif key != last:
            interleaved = True
        last = key
        hashes[key].update("\x1f".join(row).encode("utf-8"))
        hashes[key].update(b"\x1e")
    return {key: h.hexdigest() for key, h in hashes.items()}, interleaved


def _sync_csv(conn: sqlite3.Connection, library: Path, *, guide: bool, explicit: bool = False) -> None:
    """Hash each set in file order, then stream only changed sets into the same transaction.

    Standard exports group rows by set, so only a digest per set is kept in memory.
    For interleaved input, retain the historical first-seen order of sets and variations.
    """
    kind = "guide" if guide else "checklist"
    path = library / (GUIDE_FILE if guide else CHECKLIST_FILE)
    columns = GUIDE_COLUMNS if guide else CHECKLIST_COLUMNS
    stamp = _file_sig(path)
    signature = _csv_digest(path, stamp)
    signature_key = f"{kind}_csv_sig"
    if not explicit and signature == _get_meta(conn, signature_key):
        return

    def entries() -> Iterator[_CsvEntry]:
        if not signature:
            return  # Removing the CSV removes the sets it supplied.
        rows = _csv_rows(path, columns, strict=True) if explicit else _csv_rows(path, columns)
        for row in rows:
            year, brand, number = row[:3]
            if explicit and not (year and _brand_key(brand) and number.lstrip("#")):
                raise PriceDbError(f"Expected a year, maker and card number in {path}")
            maker = _brand_key(brand)
            if year and maker and (guide or number.lstrip("#")):
                yield (year, maker), row

    current, interleaved = _csv_digests(entries())
    if explicit and not current and conn.execute(f"SELECT 1 FROM {kind} WHERE origin='csv' LIMIT 1").fetchone():
        raise PriceDbError(f"No cards in {path}. The saved sets are unchanged.")
    previous = {(r["year"], r["brand_key"]): r["content_hash"] for r in conn.execute(
        "SELECT year, brand_key, content_hash FROM csv_sets WHERE kind = ?", (kind,)
    )}
    changed = {key: digest for key, digest in current.items() if previous.get(key) != digest}
    removed = previous.keys() - current.keys()
    conn.executemany(f"DELETE FROM {kind} WHERE year = ? AND brand_key = ? AND origin = 'csv'",
                     removed if explicit else removed | changed.keys())
    conn.executemany("DELETE FROM csv_sets WHERE kind = ? AND year = ? AND brand_key = ?",
                     ((kind, year, maker) for year, maker in removed))

    if changed:
        rows = ((key, row) for key, row in entries() if key in changed)
        if interleaved:
            order = {key: i for i, key in enumerate(changed)}
            rows = sorted(rows, key=lambda item: order[item[0]])
        if explicit:
            # A full export may contain only one corrected quote. Keep all
            # unaffected row IDs and let an explicitly blank price clear it.
            for key, group in itertools.groupby(rows, key=lambda item: item[0]):
                records = (dict(zip(columns, row, strict=True)) for _, row in group)
                _merge_list(conn, kind, columns, key, records, preserve_lower=False)
        else:
            fields = [*columns, "brand_key", "number_key", "origin"]
            conn.executemany(f"INSERT OR REPLACE INTO {kind} ({', '.join(fields)}) "
                             f"VALUES ({', '.join('?' for _ in fields)})",
                             ((year, row[1].upper(), *row[2:], maker, number_key(year, maker, row[2]), "csv")
                              for (year, maker), row in rows))
        conn.executemany("INSERT OR REPLACE INTO csv_sets (kind, year, brand_key, content_hash) VALUES (?, ?, ?, ?)",
                         ((kind, *key, digest) for key, digest in changed.items()))

    if _file_sig(path) != stamp:
        raise PriceDbError(f"{path} changed during import. Try again when the file is saved.")
    _set_meta(conn, signature_key, signature)


def _require_current_mirrors(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT 1 FROM meta WHERE key IN ('checklist_owned','guide_owned') AND value='1'").fetchone():
        raise PriceDbError("There are newer set lists in SQLite. Turn off CARD_GRADING_CSV_MIRROR, export the "
                           "current lists, and import-sets from the library folder before enabling it.")


def check_list_mirrors(library: Path) -> None:
    """Protect legacy commands that would otherwise read or overwrite an obsolete CSV directly."""
    if (library / DB_FILE).is_file():
        with contextlib.closing(_connect(library)) as conn:
            _require_current_mirrors(conn)


def needs_import(conn: sqlite3.Connection, library: Path, kind: str) -> bool:
    """An old digest or a native write owns this list, even if its CSV disappears."""
    path = library / (GUIDE_FILE if kind == "guide" else CHECKLIST_FILE)
    digest = _get_meta(conn, kind + "_csv_sig")
    if catalogue.csv_mirror():
        _require_current_mirrors(conn)
        return _csv_digest(path, _file_sig(path)) != digest
    return not digest and not _get_meta(conn, kind + "_owned") and path.is_file()


def ensure_synced(library: Path, sync_guide: bool = True, sync_checklist: bool = True) -> bool:
    """Bootstrap each legacy list once. Both lists migrate in the same transaction."""
    kinds = [kind for kind, wanted in (("guide", sync_guide), ("checklist", sync_checklist)) if wanted]
    if (library / DB_FILE).is_file():
        with contextlib.closing(_connect(library)) as conn:
            if not any(needs_import(conn, library, kind) for kind in kinds):
                return True
    elif not ((sync_guide and (library / GUIDE_FILE).is_file()) or
              (sync_checklist and (library / CHECKLIST_FILE).is_file())):
        return False

    with catalogue_lock(library), contextlib.closing(_connect(library)) as conn, _price_transaction(conn):
        for kind in kinds:
            if needs_import(conn, library, kind):
                _sync_csv(conn, library, guide=kind == "guide")
    return True


def import_lists(library: Path, source: Path) -> None:
    """Explicitly replace both local lists from complete exports or roll back both."""
    local = library.resolve() == source.resolve()
    if catalogue.csv_mirror() and not local:
        raise PriceDbError("Turn off CARD_GRADING_CSV_MIRROR to import set lists from another folder.")
    paths = (source / CHECKLIST_FILE, source / GUIDE_FILE)
    stamps = [_file_sig(path) for path in paths]
    if not all(stamps):
        raise PriceDbError(f"Both {CHECKLIST_FILE} and {GUIDE_FILE} are required in {source}")
    with catalogue_lock(library), contextlib.closing(_connect(library)) as conn, _price_transaction(conn):
        conn.execute("BEGIN IMMEDIATE")
        for guide in (False, True):
            _sync_csv(conn, source, guide=guide, explicit=True)
        if local:
            conn.execute("DELETE FROM meta WHERE key IN ('checklist_owned', 'guide_owned')")
        else:
            for kind in ("checklist", "guide"):
                _set_meta(conn, kind + "_owned", "1")
        if stamps != [_file_sig(path) for path in paths]:
            raise PriceDbError("The set lists changed during import. The saved lists are unchanged.")


@contextlib.contextmanager
def _edit_lists(library: Path):
    with catalogue_lock(library):
        ensure_synced(library)
        with contextlib.closing(_connect(library)) as conn, _price_transaction(conn):
            conn.execute("BEGIN IMMEDIATE")
            yield conn


def _own_sets(conn: sqlite3.Connection, kind: str, keys: set[_SetKey]) -> None:
    # Invalidate just these per-set hashes. An explicit re-import of the original
    # file must restore them even if the file digest is unchanged.
    _set_meta(conn, kind + "_owned", "1")
    conn.executemany("INSERT OR REPLACE INTO csv_sets (kind, year, brand_key, content_hash) VALUES (?, ?, ?, '')",
                     ((kind, *key) for key in keys))


def _merge_list(conn: sqlite3.Connection, table: str, columns: list[str], key: _SetKey,
                rows: Iterable[dict], *, preserve_lower: bool = True) -> bool:
    """Match by printed number and position within its variations. Never renumber the rest of a set."""
    saved = collections.defaultdict(collections.deque)
    earlier = {}
    for old in conn.execute(f"""SELECT rowid AS slot, * FROM {table}
                                WHERE year=? AND brand_key=? AND origin='csv' ORDER BY rowid""", key):
        saved[old["number_key"]].append(old)
        if table == "guide" and preserve_lower:
            earlier[old["number_key"], old["player"].strip().upper()] = old

    additions, changes = [], []
    numbers = set()
    for row in rows:
        number = card_key(row)[2]
        if table == "checklist":
            if number in numbers:
                raise PriceDbError(f"Repeated checklist number {row['year']} {row['brand']} #{row['card_number']}")
            numbers.add(number)
        row["brand"] = row["brand"].upper()
        if prior := earlier.get((number, row["player"])):
            keep_lower_prices(row, dict(prior))
        values = tuple(row[name] for name in columns)
        if saved[number]:
            old = saved[number].popleft()
            if values != tuple(old[name] for name in columns):
                changes.append((*values, old["slot"]))
        else:
            additions.append((*values, key[1], number, "csv"))

    removed = [(row["slot"],) for group in saved.values() for row in group]
    if not (additions or changes or removed):
        return False
    fields = [*columns, "brand_key", "number_key", "origin"]
    conn.executemany(f"DELETE FROM {table} WHERE rowid=?", removed)
    conn.executemany(f"UPDATE {table} SET {', '.join(f'{name}=?' for name in columns)} WHERE rowid=?", changes)
    conn.executemany(f"INSERT OR REPLACE INTO {table} ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})",
                     additions)
    return True


def replace_sets(library: Path, keys: set[_SetKey], checklist: list[dict], guide: list[dict]) -> None:
    """Install a batch of full local sets together. Leave other sets and quote sources alone."""
    with _edit_lists(library) as conn:
        for kind, columns, rows in (("checklist", CHECKLIST_COLUMNS, checklist), ("guide", GUIDE_COLUMNS, guide)):
            by_set = collections.defaultdict(list)
            for row in rows:
                by_set[card_key(row)[:2]].append(row)
            changed = {key for key in sorted(keys) if _merge_list(conn, kind, columns, key, by_set[key])}
            if changed:
                _own_sets(conn, kind, changed)


def fill_quotes(library: Path, additions: dict, today: str) -> int:
    """Fill only missing quotes on a single exact printing. A mismatch cancels the entire batch."""
    with _edit_lists(library) as conn:
        changed = set()
        count = 0
        for (key, player), addition in additions.items():
            matches = [row for row in conn.execute(
                "SELECT * FROM guide WHERE year=? AND brand_key=? AND number_key=? AND origin='csv'", key)
                if row["player"].strip().upper() == player]
            if not matches:
                raise PriceDbError(f"No exact guide entry for {player} #{key[2]}. Check the sport, set and printing.")
            if len(matches) != 1:
                raise PriceDbError(f"More than one printing matches {player} #{key[2]}.")
            row = matches[0]
            fields = [field for field in PRICE_FIELDS if addition[field] and not row[field].strip()]
            if fields:
                labels = ", ".join(PRICE_LABELS[field] for field in fields)
                detail = f"{labels} ({addition['source']}, {today})"
                source = " · ".join(filter(None, [row["source"], detail]))
                assignments = ", ".join(f"{field}=?" for field in fields)
                conn.execute(f"UPDATE guide SET {assignments}, source=? WHERE id=?",
                             (*(addition[field] for field in fields), source, row["id"]))
                count += len(fields)
                changed.add(key[:2])
        if changed:
            _own_sets(conn, "guide", changed)
        return count


def local_lists(library: Path) -> Iterator[tuple[str, list[str], Iterator[dict]]]:
    """Stream the owner's two lists from one snapshot, including unpriced variations and sources."""
    if not ensure_synced(library):
        return
    with contextlib.closing(_connect(library)) as conn:
        conn.execute("BEGIN")
        for name, table, columns in ((GUIDE_FILE, "guide", GUIDE_COLUMNS),
                                     (CHECKLIST_FILE, "checklist", CHECKLIST_COLUMNS)):
            rows = conn.execute(f"SELECT {', '.join(columns)} FROM {table} WHERE origin='csv' "
                                "ORDER BY year, brand_key, rowid")
            yield name, columns, map(dict, rows)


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
    """SQLite-backed price guide with the same ``.cards`` and ``.sets`` interface as ``prices.PriceGuide``."""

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
                chosen = _newest_lines(self._query(
                    "SELECT * FROM guide WHERE year = ? AND brand_key = ? AND number_key = ? ORDER BY id", key))
                self._cache_cards[key] = [{name: line[name] for name in GUIDE_COLUMNS} for line in chosen]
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
        self._cache_year_numbered: dict[tuple[str, str], list[dict]] = {}
        self._price_products: dict[tuple[str | None, str], list[dict]] = {}
        self._guide_numbers: dict[tuple[str, str], dict[tuple[str, ...], set[str]]] = {}
        self._guide_ready: bool | None = None
        self._has_db = ensure_synced(library, sync_guide=False, sync_checklist=True)

    def _guide_available(self) -> bool:
        if self._guide_ready is None:
            try:
                self._guide_ready = ensure_synced(self.library, sync_checklist=False)
            except PriceDbError:
                # An unreadable guide must not disable identification from a working checklist.
                self._guide_ready = False
        return self._guide_ready

    def require_guide(self, *, allow_new_library: bool = False) -> None:
        """An unavailable price list may conceal another series with the same title and number."""
        if allow_new_library and not self._has_db and not (self.library / GUIDE_FILE).is_file():
            return
        if not self._guide_available():
            raise PriceDbError("Check the local price guide before using automatic prices.")

    def other_number(self, key: tuple[str, str, str], title: list[str], *, listed: bool) -> bool:
        """Another numbered entry can disprove uniqueness, never supply a missing printed number."""
        if not self._guide_available():
            return False
        product = key[:2]
        with self._lock:
            if product not in self._guide_numbers:
                numbers: dict[tuple[str, ...], set[str]] = {}
                for row in self._query(
                        "SELECT player, card_number, number_key FROM guide WHERE year=? AND brand_key=?", product):
                    name = tuple(guide_label(row)[0])
                    if name:
                        numbers.setdefault(name, set()).add(row["number_key"])
                self._guide_numbers[product] = numbers
            numbers = self._guide_numbers[product].get(tuple(title), set())
            return (listed or key[2] in numbers) and bool(numbers - {key[2]})

    def numbered_in_year(self, year: str, number: str) -> list[dict]:
        """All series and sports with this normalized number in the requested year."""
        if not self._has_db:
            return []
        key = year, number
        with self._lock:
            if key not in self._cache_year_numbered:
                self._cache_year_numbered[key] = self._query(
                    """SELECT year, brand, card_number, player, source, as_of
                       FROM checklist WHERE year=? AND number_key=?""", key)
            return self._cache_year_numbered[key]

    def price_only_products(self, year: str | None, number: str) -> list[dict]:
        """Use extra titles only to veto a match. An uncertain year requires checking all years."""
        if not self._guide_available():
            return []
        key = year, number
        with self._lock:
            if key not in self._price_products:
                # Use the year and number index for known seasons. Keep the
                # all-years search for readings with uncertain dates.
                predicate = "g.number_key=?" if year is None else "g.year=? AND g.number_key=?"
                rows = self._query(
                    f"""SELECT g.year, g.brand, g.card_number, g.player FROM guide AS g
                       WHERE {predicate} AND NOT EXISTS (
                           SELECT 1 FROM checklist AS c WHERE c.year=g.year AND c.brand_key=g.brand_key
                           AND c.number_key=g.number_key)""", (number,) if year is None else key)
                self._price_products[key] = [entry | {"player": " ".join(guide_label(entry | {"player": alias})[0])}
                                             for entry in rows for alias in entry["player"].split(NAMES_SEPARATOR)]
            return self._price_products[key]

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


def set_lines(library: Path, sync: bool = True) -> Iterator[tuple[list[dict], list[dict]]]:
    """Read one set at a time from a single snapshot, preserving the same variation order as SqliteGuide.

    Without ``sync`` changed CSV files are not taken in, which needs the library's lock (see ``offline.guide_export``).
    """
    if not (ensure_synced(library) if sync else (library / DB_FILE).is_file()):
        return
    with contextlib.closing(_connect(library)) as conn:
        conn.execute("BEGIN")
        # The column order is explicit. Avoid a name lookup per field on each SQLite row.
        conn.row_factory = None
        fields = (*GUIDE_COLUMNS, "id", "origin", "brand_key", "number_key")
        keys = conn.execute("""SELECT year, brand_key FROM checklist UNION
                               SELECT year, brand_key FROM guide ORDER BY year, brand_key""")
        for key in keys:
            checklist = [{"year": year, "brand": brand, "card_number": number, "player": player}
                         for year, brand, number, player in conn.execute(
                             """SELECT year, brand, card_number, player FROM checklist
                                WHERE year = ? AND brand_key = ? ORDER BY rowid""", key)]
            chosen = _newest_lines([dict(zip(fields, row, strict=True)) for row in conn.execute(
                f"""SELECT {_GUIDE_FIELDS}, id, origin, brand_key, number_key
                   FROM guide WHERE year = ? AND brand_key = ? ORDER BY id""", key)])
            # These dictionaries are local to this set. Drop the four lookup
            # fields in place instead of copying every price into a second row.
            for line in chosen:
                del line["id"], line["origin"], line["brand_key"], line["number_key"]
            yield checklist, chosen


def all_lines(library: Path) -> tuple[list[dict], list[dict]]:
    """Return all checklists and prices for callers that need to keep the whole guide in memory."""
    checklist, guide = [], []
    for cards, prices in set_lines(library):
        checklist.extend(cards)
        guide.extend(prices)
    return checklist, guide


def _guide_coverage(conn: sqlite3.Connection) -> dict:
    """Count priced numbers. Only a blank overlapping another source can hide an entire older quote."""
    summary = {
        (row["year"], row["brand_key"]): dict(row)
        for row in conn.execute(
            f"""SELECT year, brand_key, MAX(brand) AS brand,
                       COUNT(DISTINCT CASE WHEN {_HAS_PRICE} THEN number_key END) AS guide_rows,
                       COUNT(DISTINCT CASE WHEN price_psa8 != '' THEN number_key END) AS psa8_rows
                FROM guide GROUP BY year, brand_key""")
    }
    # Keep this bounded to one card number. Use the lookup's actual dates and printing rules.
    for key in conn.execute(f"""
            SELECT DISTINCT year, brand_key, number_key FROM guide AS g
            WHERE NOT ({_HAS_PRICE}) AND EXISTS (
                SELECT 1 FROM guide WHERE year=g.year AND brand_key=g.brand_key AND number_key=g.number_key
                AND origin != g.origin AND ({_HAS_PRICE}))"""):
        listed = [dict(row) for row in conn.execute(
            "SELECT * FROM guide WHERE year=? AND brand_key=? AND number_key=? ORDER BY id", tuple(key))]
        chosen = _newest_lines(listed)
        counts = summary[key[:2]]
        if not any(map(has_price, chosen)):
            counts["guide_rows"] -= 1
        if any(row["price_psa8"] for row in listed) and not any(row["price_psa8"] for row in chosen):
            counts["psa8_rows"] -= 1
    return summary


def _counts(conn: sqlite3.Connection) -> dict:
    coverage = _guide_coverage(conn)
    guide_sets = len(coverage)
    guide_rows = sum(row["guide_rows"] for row in coverage.values())
    psa8_rows = sum(row["psa8_rows"] for row in coverage.values())
    checklist_rows = conn.execute("SELECT COUNT(*) FROM checklist").fetchone()[0]
    checklist_sets = conn.execute("SELECT COUNT(*) FROM (SELECT DISTINCT year, brand_key FROM checklist)").fetchone()[0]
    return {"sets": max(guide_sets, checklist_sets), "guide_rows": guide_rows, "checklist_rows": checklist_rows,
            "psa8_rows": psa8_rows, "last_import": _get_meta(conn, "last_import")}


class StatsCache:
    """Keep one app's counts until the next committed guide or checklist change."""

    def __init__(self):
        self._lock = threading.Lock()
        self._revision = ""
        self._counts: dict = {}

    def read(self, conn: sqlite3.Connection) -> dict:
        with self._lock:
            # The revision and counts must come from the same SQLite snapshot.
            revision = _get_meta(conn, "revision")
            if not revision or revision != self._revision:
                self._counts = _counts(conn)
                self._revision = revision
            return self._counts.copy()


def stats(library: Path, *, cache: StatsCache | None = None) -> dict:
    """Summary of the library's SQLite price & checklist database."""
    if ensure_synced(library):
        with contextlib.closing(_connect(library)) as conn:
            conn.execute("BEGIN")
            summary = cache.read(conn) if cache else _counts(conn)
    else:
        summary = {"sets": 0, "guide_rows": 0, "checklist_rows": 0, "psa8_rows": 0, "last_import": ""}
    summary["has_token"] = bool(os.environ.get(TOKEN_VARIABLE))
    return summary


def set_breakdown(library: Path) -> list[dict]:
    """Per-set counts (guide rows, PSA 8 coverage, checklist rows) in ``prices.db``."""
    if not ensure_synced(library, sync_guide=True, sync_checklist=True):
        return []
    with contextlib.closing(_connect(library)) as conn:
        conn.execute("BEGIN")
        guide = _guide_coverage(conn)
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


def has_price(entry: dict) -> bool:
    return any(entry.get(key) for key in PRICE_FIELDS)


def guide_printings(entries: list[dict]) -> list[dict]:
    """Keep distinct printings even if another list will supply the first price for this title."""
    priced = [entry for entry in entries if has_price(entry)]
    if len(priced) == len(entries):
        return priced

    def printing(entry):
        name, label = _printing(entry)
        return (entry["card_number"], tuple(name)), label

    labels: dict[tuple[str, tuple[str, ...]], set[str]] = {}
    for entry in entries:
        title, label = printing(entry)
        if has_price(entry):
            labels.setdefault(title, set()).add(label)
        elif label:
            # A bare name alone is already on the checklist. A printing would be lost there.
            labels.setdefault(title, set())
    for entry in entries:
        if has_price(entry):
            continue
        title, label = printing(entry)
        # A repeated line or rookie flag does not establish a new printing.
        if title in labels and label not in labels[title]:
            labels[title].add(label)
            priced.append(entry)
    return priced


def keep_lower_prices(entry: dict, previous: dict) -> None:
    """Fill gaps in grades 1–8 for the same printing, keeping the previous attribution."""
    if not has_price(entry):
        return  # A known but unpriced printing must not revive a withdrawn quote.
    kept = []
    for grade in range(8, 0, -1):
        key = GRADED_FIELDS[grade]
        if not entry[key] and (price := parse_amount(previous.get(key, ""), allow_zero=False)):
            entry[key] = price
            kept.append(str(grade))
    if kept and previous.get("source"):
        # (the list that they were in to begin with, however many without them came after it)
        source = re.split(r"PSA [\d/]+: ", previous["source"])[-1]
        if source not in entry["source"]:
            entry["source"] = f"{entry['source']}; PSA {'/'.join(kept)}: {source}".strip("; ")


def _withhold_product(row: dict, warning: str) -> bool:
    """Retire an automatic quote while retaining the saved identity for the collector to resolve."""
    from card_grading import prices

    if row.get("price_product") == BY_HAND:
        return False
    held = prices.guide_prices(row | {"card_code": "", "identify_note": warning}, [])
    if all(row.get(k, "") == v for k, v in held.items()):
        return False
    row.update(held)
    return True


def _check_imported_products(library: Path, affected: set[tuple[str, str]]) -> None:
    """An import may end with database statistics, or its requested follow-up lookup may never run."""
    from card_grading import activity, sets

    if not catalogue_exists(library):
        return
    columns, rows = read_catalogue(library / CATALOGUE_FILE)
    changed = False
    with SqliteChecklist(library) as checklist:
        checklist.require_guide()
        for row in rows:
            if not row.get("card_code") or not row.get("price_product") or row["price_product"] == BY_HAND:
                continue
            year, _, number = card_key(row)
            if (year, number) in affected and (warning := sets.product_warning(row, checklist)):
                changed |= _withhold_product(row, warning)
    if changed:
        activity.commit(library, "Updated prices", (columns + PRICE_COLUMNS, rows), kind="prices")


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

    Populates both the ``guide`` table (ungraded and grades 1–10) and the ``checklist``
    table for every imported set, replacing existing entries for those sets while keeping
    other sets untouched. A card of those sets that the file does not name keeps its entries: the file may
    have been cut off or filtered, and may lack a card that ``checklist.csv`` has.
    """
    override_year = season_year(year) if year else ""
    if year and not override_year:
        raise PriceDbError("Supply a year or consecutive season, for example 1979 or 1979-80")
    override_brand = (brand or "").strip().upper()
    category = (sport or "").strip().lower()
    if category in ("", "all") and (label := _SPORT_LABEL.search(override_brand)):
        category = label[1].lower()
    if override_brand and category in SPORTS:
        override_brand = sport_brand(override_brand, category)
        if not override_brand:
            raise PriceDbError("Supply a maker that matches the selected sport")
    stream, default_label = _open_csv_source(source)
    as_of = as_of or datetime.date.today().isoformat()
    label = source_label.strip() or f"SportsCardsPro CSV ({default_label})"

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
                # A single-set export can still carry a conflicting sport in its genre column.
                console = raw_row.get(console_col) if console_col else f"{override_year} {override_brand}"
                parsed_set = parse_console_name(console or "", raw_row.get(genre_col or "") or "", sport=sport)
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

                amounts = {key: parse_amount(raw_row.get(col or "") or "", allow_zero=False)
                           for key, col in price_cols.items()}
                psa9, psa10 = amounts["price_psa9"], amounts["price_psa10"]
                if cap_psa10 and psa10 and (not psa9 or float(psa10) > MAX_PSA10_FACTOR * float(psa9)):
                    amounts["price_psa10"] = ""

                set_key = (row_year, card_key({"brand": row_brand})[1])
                parsed_card["card_number"] = import_number(*set_key, parsed_card)
                sets_display_brand[set_key] = row_brand

                known = sets_names.setdefault(set_key, {}).setdefault(parsed_card["card_number"], [])
                name = parsed_card["name"]
                if name not in known:
                    known.append(name)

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
                    **amounts,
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
        affected = set()
        with contextlib.closing(_connect(library)) as conn:
            with _price_transaction(conn):
                for set_key, numbers in sets_names.items():
                    set_year, brand_key = set_key
                    display_brand = sets_display_brand[set_key]

                    # Preserve earlier mid-grade / PSA 8 prices if incoming import has none for a card
                    prior: dict[str, list[dict]] = {}
                    previous_lines = [dict(row) for row in conn.execute(
                        "SELECT * FROM guide WHERE year = ? AND brand_key = ?", (set_year, brand_key))]
                    for row in _newest_lines(previous_lines):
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

                    guide_batch = []
                    entries = [(entry["card_number"].strip().lstrip("#").lower(), entry)
                               for entry in guide_printings(sets_guide.get(set_key, []))]
                    incoming: dict[str, list[dict]] = {}
                    for num_key, entry in entries:
                        incoming.setdefault(num_key, []).append(entry)
                    # The export replaces its earlier numbers, but another player or printing from
                    # the local CSV must remain available even if its file has not changed.
                    replaced = {line[2] for line in checklist_batch}
                    affected.update((set_year, number) for number in replaced)
                    remove = []
                    for old in previous_lines:
                        number = old["number_key"]
                        if number not in replaced:
                            continue
                        options = incoming.get(number, [])
                        alone = len(prior[number]) == len(options) == 1
                        if old["origin"] != "csv" or (has_price(old) and any(
                                has_price(new) and _same_printing(old, new, alone=alone) for new in options)):
                            remove.append((old["id"],))
                    conn.executemany("DELETE FROM guide WHERE id = ?", remove)
                    for num_key, entry in entries:
                        earlier = prior.get(num_key, [])
                        previous = next((row for row in earlier if _same_printing(
                            row, entry, alone=len(earlier) == len(incoming[num_key]) == 1)), None)
                        if previous:
                            keep_lower_prices(entry, previous)
                        if entry["price_psa8"]:
                            psa8_inserted += 1
                        guide_batch.append(dict(entry, brand_key=brand_key, number_key=num_key,
                                                origin="sportscardspro"))
                    conn.executemany(_INSERT_GUIDE, guide_batch)
                    guide_inserted += sum(map(has_price, guide_batch))

                _set_meta(conn, "last_import", f"{label} ({as_of})")
        _check_imported_products(library, affected)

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
    named = {year, *brand_words, "card", "cards", "mini"}
    # Only baseball omits its sport from the stored maker. Other categories are never filler words.
    if not any(s in brand_words for s in QUALIFIED_SPORTS):
        named.add("baseball")
    if re.search("[A-Za-z]", row.get("card_number") or ""):   # 11T and U-5 are of the Traded and Update sets only
        named |= {"traded", "update"}
    if set(set_words) - named:
        return False
    # Prevent standard cards from matching Mini sets (and vice versa)
    wants_mini = "mini" in brand_words or (row.get("card_size") or "").strip().lower() == "mini"
    if wants_mini != ("mini" in set_words):
        return False
    _, maker, number = card_key(row)
    parsed = parse_product_name(name)
    if not number or not parsed or number != set_number(
            year, maker, parsed["card_number"], parsed["variation"]).lower():
        return False
    # A common surname, photo credit or alternate printing at that number is insufficient.
    return bool(row.get("player") and _same_printing(
        row, {"player": name, "card_number": parsed["card_number"]}, alone=False))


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
    """Extract ungraded and PSA 1–10 prices (dollars) from a PriceCharting API response."""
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
                records = [dict(line) for line in conn.execute(
                    "SELECT * FROM guide WHERE year = ? AND brand_key = ? AND number_key = ?",
                    (year, brand_key, num_key))]
                # Preserve imported guide rows, including other players and printings at the same number.
                same = [line for line in records if _same_printing(line, row, alone=False)]
                prior = _newest_lines([line for line in same if line["origin"] != "api"])
                old = [line for line in same if line["origin"] == "api"]
                conn.executemany("DELETE FROM guide WHERE id = ?", [(line["id"],) for line in old])
                entry = dict(amounts, year=year, brand=brand, brand_key=brand_key, number_key=num_key,
                             card_number=card_number, player=player, source=source, as_of=as_of, origin="api")
                if len(prior) == 1:
                    entry["player"] = prior[0]["player"]
                if len(old) == 1:
                    keep_lower_prices(entry, old[0])
                conn.execute(_INSERT_GUIDE, entry)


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

    from card_grading import prices, sets

    ensure_synced(library, sync_guide=True, sync_checklist=True)
    _, rows = read_catalogue(catalogue_path)

    by_key: dict[tuple[str, str, str], list[dict]] = {}
    disputed_pages = prices._disputed_pairs(library, rows)
    recheck = set()
    disputed: set[tuple[str, str, str]] = set()
    with SqliteChecklist(library) as checklist:
        checklist.require_guide(allow_new_library=True)
        for row in rows:
            if batch and row.get("batch") != batch:
                continue
            if miscut.held(row) or (row.get("price_product") == BY_HAND and not redo):
                continue
            key = card_key(row)
            if not all(key) or not row.get("card_code"):
                continue
            if prices._review_hold(library, row, disputed_pages=disputed_pages):
                recheck.add(row["card_id"])
                continue
            # A newly added series can invalidate even a complete automatic quote.
            if warning := sets.product_warning(row, checklist):
                if key not in disputed:
                    say(f"{row['card_code']} — {warning}")
                disputed.add(key)
                continue
            if not redo and only_missing:
                # Look up cards missing prices altogether OR missing PSA 8
                has_any = any(row.get(col) for col in PRICE_FIELDS)
                if has_any and row.get("price_psa8"):
                    continue
            by_key.setdefault(key, []).append(row)

    todo = list(by_key.items())
    if not todo and not disputed and not recheck:
        return 0, 0

    as_of = datetime.date.today().isoformat()
    updates: dict[tuple[str, str, str], tuple[dict, dict]] = {}
    saved = ""   # the entry of this look-up in Activity
    looked_up = 0
    found = 0
    failure: Exception | None = None

    def cache_match(key: tuple[str, str, str], row: dict, product: dict, amounts: dict) -> bool:
        # The guide can change while waiting for the adapter. Never hold a catalogue lock during a request.
        with catalogue_lock(library), SqliteChecklist(library) as checklist:
            checklist.require_guide(allow_new_library=True)
            if sets.product_warning(row, checklist):
                disputed.add(key)
                return False
            _upsert_api_entry(library, row, product, amounts, as_of)
            return True

    def flush() -> None:
        nonlocal saved
        if not updates and not disputed and not recheck:
            return
        from card_grading import activity

        with catalogue_lock(library), SqliteChecklist(library) as checklist:
            checklist.require_guide(allow_new_library=True)
            columns, current = read_catalogue(catalogue_path)
            # An image owner or a confirmed link may have changed during the lookup.
            current_disputes = prices._disputed_pairs(library, current)
            # A newly cached explicit series can also disqualify a bare maker at the same number.
            affected = {(year, number) for year, _, number in updates}
            changed = False
            for row in current:
                if (batch and row.get("batch") != batch) or miscut.held(row):
                    continue
                key = card_key(row)
                rival = row.get("price_product") and (key[0], key[2]) in affected
                if (not row.get("card_code") or not (rival or key in updates or key in disputed
                                                     or row["card_id"] in recheck)):
                    continue
                previous = row.copy()
                if prices._review_hold(library, row, disputed_pages=current_disputes):
                    changed |= previous != row
                    continue
                # An explicit set choice on one copy cannot resolve another copy with the same printed number.
                if warning := sets.product_warning(row, checklist):
                    changed |= _withhold_product(row, warning)
                    continue
                if row.get("price_product") == BY_HAND and not redo:
                    continue
                product, patch = updates.get(key, ({}, {}))
                # a misread number puts another player's card under the same key
                if patch and is_api_match(row, product):
                    prices.forget_prices(row)
                    row.update(patch)
                    row["price_dearest"] = ""
                    row["price_binding"] = prices._binding(row)
                    changed = True
            if changed:
                saved = activity.commit(library, "Updated prices", (columns + PRICE_COLUMNS, current), kind="prices",
                                        after_record=activity.continues(saved)) or saved
        updates.clear()
        disputed.clear()
        recheck.clear()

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
                if any(amounts.values()) and cache_match(key, match, product, amounts):
                    found += 1
                    label = f"PriceCharting API: {product.get('console-name', '')} — {product.get('product-name', '')}"
                    # Do not import the first matching copy's saved prices into the rest of the group.
                    patch = amounts.copy()
                    updates[key] = product, patch | {
                        "price_note": _leave_out_freak_sale(library, key[:2], patch),
                        "price_product": label.strip(" —"),
                        "priced_at": as_of,
                    }
                    say(
                        f"{looked_up} of {len(todo)}: {sample.get('card_code')} — "
                        + " / ".join(
                            f"{PRICE_LABELS[col]} ${amounts[col]}" for col in PRICE_FIELDS
                            if amounts[col]
                        )
                    )
                else:
                    note = "check the series before pricing" if any(amounts.values()) else "found, no prices"
                    say(f"{looked_up} of {len(todo)}: {sample.get('card_code')} — {note}")
            else:
                say(f"{looked_up} of {len(todo)}: {sample.get('card_code')} — no match")

            if len(updates) >= API_SAVE_EVERY:
                flush()
    finally:
        flush()

    if failure is not None:
        raise PriceDbError(f"{failure} (after {looked_up} of {len(todo)} cards; fetched prices were saved)")
    return looked_up, found
