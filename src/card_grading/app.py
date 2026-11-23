"""A local web app for a card library: scan, identify, check sets, assess condition and price from the browser.

USAGE:
    card-grading-app --library ./my_cards

The app opens in the browser (http://localhost:8765) and works on one card library (see
``card-grading-scan``). Its buttons run the steps that the other commands run:

- Scan: scans the cards in the feeder, or imports a folder of scans, into a batch
- Identify: lets the vision model read the cards (``card-grading-identify``)
- Assess: measures the centring, corners and border condition of every card
- Prices: looks up local SQLite / SportsCardsPro / PriceCharting prices and flags cards worth grading

Every card can be opened to inspect at full resolution, correct what was read, turn or swap its
images, re-measure its condition, or fill in your own grade, value, rarity and category. All of it
is kept in the library's catalogue (``cards.csv``).

The app only listens on this computer unless ``--host`` says otherwise. It has no login: do not
make it reachable from a network that you do not trust.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import csv
import datetime
import hmac
import io
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageOps

from card_grading import (
    assess,
    backup,
    capture,
    condition,
    duplicates,
    grader,
    identify,
    offline,
    pricedb,
    prices,
    scans,
    sets,
)
from card_grading.capture import CATALOGUE_FILE
from card_grading.centering import Centering, combined, scan_start
from card_grading.centering import measure_centering as measure_centering_of

DEFAULT_PORT = 8765
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
INDEX_FILE = Path(__file__).parent / "app_static" / "index.html"
GRADES = tuple(range(1, 11))

# the columns that the app adds to the catalogue
# ``kept_apart`` says "yes" of a card that you have taken out of its box, as the app said to (see ``set aside``)
KEPT_APART_COLUMN = "kept_apart"
TRIAGE_COLUMN = "triage"
# what you decided about a card. (A card that is to be scanned once more is no longer marked by hand: the
# closer-look list is worked out, see ``closer_look``)
TRIAGE_VALUES = ("", "evaluate", "submit", "pass")
CORNER_CROP_FRACTION = 0.22
SUBMISSION_COLUMNS = [
    "card_id", "batch", "year", "brand", "card_number", "player", "scan_grade",
    "centering_left_right", "centering_top_bottom", "price_ungraded",
    "judged_grade", "judged_price", "est_fee", "est_net_gain", "note",
]
APP_COLUMNS = ["own_grade", "value", "rarity", "category", KEPT_APART_COLUMN, TRIAGE_COLUMN, *assess.CENTERING_COLUMNS,
               *condition.CONDITION_COLUMNS, prices.SCAN_GRADE_COLUMN, *grader.AI_GRADE_COLUMNS,
               *duplicates.DUPLICATE_COLUMNS, duplicates.SECOND_LOOK_COLUMN, *prices.PRICE_COLUMNS]
# what can be changed by hand; a change to one of the code's parts gives the card a new code
CODE_FIELDS = identify.CODE_FIELDS
EDITABLE_FIELDS = (*CODE_FIELDS, "team", "player_position", "status", "note", "own_grade", "value", "rarity",
                   "category", KEPT_APART_COLUMN, TRIAGE_COLUMN, duplicates.DUPLICATE_COLUMN, *prices.PRICE_FIELDS)
# What you set for a library, kept in its folder: the grading fee, the least that grading has to
# earn and the least that a card has to sell for to be set aside (dollars); whether new cards are
# read and priced right after they are scanned; and whether the Mac says so when cards are to be set aside
SETTINGS_FILE = "settings.json"
DEFAULT_SETTINGS = {"fee": 25.0, "min_gain": 50.0, "keep_value": 5.0, "auto": True, "notify": True}
# ... and the card reader: the address of the model server that reads the cards (several, separated by
# commas, share the work) and the model that it offers. Until they are set, they are the address that the
# app was started with (``--url``) and ``identify.DEFAULT_MODEL``
READER_URL, READER_MODEL = "reader_url", "reader_model"
GRADER_URL = "grader_url"
MAX_FIELD_LENGTH = 200
# How old what is known of the card reader may be (seconds) before a look at the app's state has it asked
# again. The state is asked for every few seconds, so it only ever hands out what was found last
READER_CHECK_EVERY_SECONDS = 30.0

JOB_LOG_LINES = 200
# The app does two things at a time, each in a lane of its own. Cards come in through the scan lane: the
# feeder, a folder of scans, an upload from the phone. Everything that is worked out about them afterwards
# (they are measured, read, priced and graded) happens in the work lane, behind the scenes, so that the
# next stack can go through the scanner meanwhile. The tools of the Tools view run in the work lane too
SCAN_LANE, WORK_LANE = "scan", "work"
LANES = (SCAN_LANE, WORK_LANE)
# the job that works through the cards that wait (see ``CardApp._work_through``), by what it is called
PIPELINE_JOB, MEASURE_JOB = "Label and score", "Measure"
# the steps of that job, in their order
STEP_MEASURE, STEP_READ, STEP_PRICE, STEP_GRADE = "measure", "read", "price", "grade"
# Cards that wait for a model server that does not answer are tried again by themselves: this long after
# the app was started, this long after a go that left cards waiting, and at most this long when go after
# go gets nowhere (seconds). None: not by themselves (the tests)
PIPELINE_START_SECONDS: float | None = 5.0
PIPELINE_RETRY_SECONDS: float | None = 60.0
PIPELINE_RETRY_MAX_SECONDS = 600.0
# the grades of the AI grader are saved as they come, this many cards at a time; and the cards are no
# longer sent to a grader that failed this many of them in a row
GRADE_SAVE_EVERY = 10
GRADE_MAX_FAILED_IN_A_ROW = 3
# what the page sends is a few lines of JSON; image uploads from iOS/Mac may be larger
MAX_REQUEST_BYTES = 1_000_000
MAX_UPLOAD_BYTES = 50_000_000
MAX_UPLOAD_CARDS = 40
# The uploads that the library has taken in, by the name that the phone gave each of them (``upload_id``): an
# upload that comes again under a name that is known here is answered and not added a second time. The phone
# sends an upload again when it did not get the answer to it. Only the latest are kept
UPLOADS_FILE = "uploads.json"
UPLOADS_KEPT = 500
_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
APP_TOKEN_ENV = "CARD_GRADING_APP_TOKEN"
THUMBNAIL_CACHE_SIZE = 1000
_SAFE_CARD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class ApiError(Exception):
    """A request that cannot be carried out; the message is shown in the app."""

    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


def _safe_card_id(card_id: str) -> str:
    """Validate that ``card_id`` is a safe single path token (no traversal or separators)."""
    cleaned = str(card_id or "").strip()
    if not cleaned or ".." in cleaned or not _SAFE_CARD_ID_RE.fullmatch(cleaned):
        raise ApiError("Invalid card_id", HTTPStatus.BAD_REQUEST)
    return cleaned


def read_catalogue(library: Path) -> tuple[list[str], list[dict]]:
    """The columns and rows of a library's catalogue; both empty when it has none yet."""
    return capture.read_catalogue(library / CATALOGUE_FILE)


def write_catalogue(library: Path, columns: list[str], rows: list[dict]) -> None:
    """Replace a library's catalogue, adding the app's columns to it."""
    columns = columns + [column for column in APP_COLUMNS if column not in columns]
    capture.write_catalogue(library / CATALOGUE_FILE, columns, rows)


def _stored_settings(library: Path) -> dict:
    """What a library's ``settings.json`` says, as far as it can be read."""
    try:
        stored = json.loads((library / SETTINGS_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _endpoint_setting(name: str, value: object) -> str:
    """Validate a server URL or model name setting as it is kept. Raises ApiError when invalid."""
    if not isinstance(value, str) or len(value) > 5 * MAX_FIELD_LENGTH:
        raise ApiError(f"{name}: a text is expected")
    if name == READER_MODEL:
        return " ".join(value.split())
    servers = identify._servers(value)
    if name == GRADER_URL and len(servers) > 1:
        raise ApiError(f"{name}: a single address starting with http:// or https:// is expected")
    example = grader.DEFAULT_GRADER_URL if name == GRADER_URL else identify.DEFAULT_URL
    for server in servers:
        parts = urllib.parse.urlsplit(server)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ApiError(f"{name}: an address starts with http:// or https://, such as {example}")
    return ",".join(servers)


def load_settings(library: Path, reader_url: str = identify.DEFAULT_URL,
                  grader_url: str = grader.DEFAULT_GRADER_URL) -> dict:
    """The settings of a library: what its ``settings.json`` says, and the defaults for the rest.

    ``reader_url`` and ``grader_url`` are used for a library that has none of its own.
    """
    stored = _stored_settings(library)
    loaded = dict(DEFAULT_SETTINGS)
    for name, default in DEFAULT_SETTINGS.items():
        value = stored.get(name)
        if isinstance(default, bool):
            if isinstance(value, bool):
                loaded[name] = value
        elif not isinstance(value, bool) and isinstance(value, (int, float)) and 0 <= value < 1e9:
            loaded[name] = float(value)
    for name, default in ((READER_URL, reader_url), (READER_MODEL, identify.DEFAULT_MODEL), (GRADER_URL, grader_url)):
        loaded[name] = default
        if isinstance(stored.get(name), str):
            try:
                loaded[name] = _endpoint_setting(name, stored[name]) or default
            except ApiError:   # an address that is none: as if none was set
                pass
    return loaded


def save_settings(library: Path, changes: dict, reader_url: str = identify.DEFAULT_URL,
                  grader_url: str = grader.DEFAULT_GRADER_URL) -> dict:
    """Change settings of a library. Returns all of them. Raises ApiError for a setting or value that is none.

    An address or a model that is given as nothing goes back to what the app was started with:
    only what was set is kept in the file.
    """
    settings = load_settings(library, reader_url, grader_url)
    stored_raw = _stored_settings(library)
    endpoints = {name: value for name in (READER_URL, READER_MODEL, GRADER_URL)
                 if (value := stored_raw.get(name)) and isinstance(value, str)}
    for name, value in changes.items():
        if name in (READER_URL, READER_MODEL, GRADER_URL):
            endpoints[name] = _endpoint_setting(name, value)
            continue
        default = DEFAULT_SETTINGS.get(name)
        if default is None:
            raise ApiError(f"No such setting: {name}")
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ApiError(f"{name}: true or false")
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e9:
            raise ApiError(f"{name}: an amount such as 25")
        settings[name] = type(default)(value)
    kept = {name: settings[name] for name in DEFAULT_SETTINGS}
    kept |= {name: value for name, value in endpoints.items() if value}
    temporary = library / (SETTINGS_FILE + ".tmp")
    temporary.write_text(json.dumps(kept, indent=2) + "\n")
    temporary.replace(library / SETTINGS_FILE)
    return load_settings(library, reader_url, grader_url)


def is_unread(row: dict) -> bool:
    """Whether a card has not been read yet: it has no code, and nothing says why it has none."""
    return not (row.get("card_code") or row.get("identify_note"))


def load_places(rows: list[dict]) -> dict[str, tuple[int, int]]:
    """For every card: which card of its feeder load it is (the first that was scanned is 1), and the load's size."""
    loads: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        loads.setdefault((row.get("batch") or "", row.get("scanned_at") or ""), []).append(row)
    places = {}
    for load in loads.values():
        load.sort(key=lambda row: int(row["position"]) if str(row.get("position") or "").isdigit() else 0)
        places |= {row["card_id"]: (place, len(load)) for place, row in enumerate(load, start=1)}
    return places


def set_aside(row: dict, settings: dict) -> list[str]:
    """Why a card is to be kept apart from its box (see ``prices.set_aside_reasons``), by the library's settings."""
    return prices.set_aside_reasons(row, settings["fee"], settings["min_gain"], settings["keep_value"])


def money(amount: float | None) -> str:
    """An amount as the page gets it: two decimals, and nothing when there is none."""
    return "" if amount is None else f"{amount:.2f}"


def worth(row: dict) -> float:
    """What a card is worth as it is: the value that you gave it, else what it sells for ungraded."""
    return prices._price(row, "value") or prices._price(row, "price_ungraded")


def needs_look(row: dict) -> bool:
    """Whether a card needs a look: its scan does, or it was read and what was read gives no code."""
    return row.get("status") == capture.STATUS_REVIEW or (not row.get("card_code") and bool(row.get("identify_note")))


def ladder(row: dict, fee: float) -> list[dict]:
    """What a card sells for ungraded and in every grade, as the page shows it, the lowest first.

    ``net`` is what grading it earns in that grade: the price, less the ungraded price and the
    fee. ``mark`` says which grade grading it is judged by and which is its long shot (see
    ``prices.judged_grade`` and ``prices.long_shot``); ``ruled_out`` marks a grade that what was
    measured on its scans does not allow.
    """
    judged, shot, allowed = prices.judged_grade(row), prices.long_shot(row), prices.ruled_out_above(row)
    has_direct_grade = prices.own_grade(row) is not None or prices.ai_grade(row) is not None
    ungraded = prices._price(row, "price_ungraded")
    rungs = [{"grade": "raw", "price": money(ungraded or None), "net": "", "mark": "", "ruled_out": False}]
    for grade in sorted(prices.GRADED_FIELDS):
        price = prices._price(row, prices.GRADED_FIELDS[grade])
        mark = "judged" if judged and judged[0] == grade else "long" if shot and shot[0] == grade else ""
        rungs.append({"grade": str(grade), "price": money(price or None),
                      "net": money(price - ungraded - fee) if price else "", "mark": mark,
                      "ruled_out": False if has_direct_grade else grade > allowed})
    return rungs


def _dpi(row: dict) -> float:
    """The resolution that a card was scanned at; 0 when the catalogue does not say."""
    try:
        return float(row.get("dpi") or 0)
    except ValueError:
        return 0.0


def finest_scans(rows: list[dict]) -> dict[str, float]:
    """For every card: the highest resolution (dpi) among its scans, those of a second look counted in."""
    groups = same_card(rows)
    return {row["card_id"]: max(_dpi(scan) for scan in groups.get(row["card_id"], [row])) for row in rows}


def closer_look(row: dict, settings: dict, finest_dpi: float) -> str:
    """Why a card is to be scanned once more for a closer look, in a few words; empty when it is not.

    That is a card that grading could pay for (it is worth grading as it is judged, or as its
    long shot: see ``card_view``), whose scans leave that grade open and have not shown enough
    to rest it on: fewer than four corners of its front, or nothing at ``condition.FINE_DPI`` or
    more. A second look at 600 dpi, with the other long edge first, shows the rest. The card is
    off the list once its scans show all four corners at such a resolution, or rule the grade
    out so that grading no longer pays. A rescan is no card of its own, and is never on it.
    """
    if row.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN:
        return ""
    fee, min_gain = settings["fee"], settings["min_gain"]
    gain, long_gain = prices.grading_gain(row, fee), prices.long_shot_gain(row, fee)
    if not any(earned is not None and earned >= min_gain for earned in (gain, long_gain)):
        return ""
    seen = (row.get("corners_seen") or "").strip()
    reasons = []
    if not seen.isdigit():
        reasons.append("not measured yet")
    elif int(seen) == 0:
        reasons.append("no corner of the front seen")
    elif int(seen) < len(condition.CORNERS):
        reasons.append(f"{seen} of {len(condition.CORNERS)} front corners seen")
    if finest_dpi < condition.FINE_DPI:
        reasons.append(f"scanned at {finest_dpi:.0f} dpi only" if finest_dpi else "resolution of its scan not known")
    return "; ".join(reasons)


def card_view(row: dict, settings: dict | None = None, places: dict | None = None,
              finest: dict[str, float] | None = None) -> dict:
    """A card as the page gets it: its row, and what follows from it.

    That is the grade that grading it is judged by and the higher grade that it may still reach
    (see ``prices.judged_grade`` and ``prices.long_shot``), what grading it earns at the
    library's fee and whether that is enough (``worth_grading``, ``long_shot``), why it is to be
    set aside (the reasons, with "; " between them), why it is on the closer-look list
    (``finest`` says how fine the scans of every card are: see ``finest_scans``), and its place
    in its feeder load. All of it is worked out here, once: the page and the apps only show it.
    """
    # the fingerprints are only of use to the duplicate check
    view = {column: value for column, value in row.items() if column != duplicates.FINGERPRINT_COLUMN}
    effective_settings = settings or DEFAULT_SETTINGS
    fee, min_gain = effective_settings["fee"], effective_settings["min_gain"]
    view["unread"], view["needs_look"] = is_unread(row), needs_look(row)
    view["worth"] = money(worth(row) or None)
    judged, centring = prices.judged_grade(row), prices.centring_grade(row)
    view["judged_grade"], view["judged_price"] = (str(judged[0]), f"{judged[1]:.2f}") if judged else ("", "")
    view["centring_grade"] = "" if centring is None else str(centring)
    # the highest grade that nothing seen on the scans rules out: by the centring, the corners and the border
    scanned = prices.scan_grade(row)
    view["scan_grade"] = "" if scanned is None else str(scanned)
    shot = prices.long_shot(row)
    view["long_grade"], view["long_price"] = (str(shot[0]), f"{shot[1]:.2f}") if shot else ("", "")
    # what grading earns in the grade that the card is judged by, and in the higher one that it may reach
    gain, long_gain = prices.grading_gain(row, fee), prices.long_shot_gain(row, fee)
    view["grading_gain"], view["long_gain"] = money(gain), money(long_gain)
    view["worth_grading"] = gain is not None and gain >= min_gain
    view["long_shot"] = long_gain is not None and long_gain >= min_gain and not view["worth_grading"]
    view["grading_note"] = prices.grading_note(row)
    view["ladder"] = ladder(row, fee)
    view["set_aside"] = "; ".join(set_aside(row, effective_settings))
    view["closer_look"] = closer_look(row, effective_settings, (finest or {}).get(row.get("card_id"), _dpi(row)))
    view["load_place"], view["load_size"] = (places or {}).get(row.get("card_id"), ("", ""))
    # (a mark that is no longer one, from a catalogue of before: the closer-look list has taken its place)
    view[TRIAGE_COLUMN] = view.get(TRIAGE_COLUMN) if view.get(TRIAGE_COLUMN) in TRIAGE_VALUES else ""
    # how many of the front's four corners a scan showed; empty for a card that was not measured (or not since
    # that is counted)
    view.setdefault("corners_seen", "")
    ai_probs = grader.parse_probs(row.get("ai_probs"))
    view.setdefault("ai_grade", "")
    view.setdefault("ai_expected", "")
    view.setdefault("ai_probs", "")
    view.setdefault("ai_model", "")
    view["ai_prob_map"] = {str(grade): prob for grade, prob in sorted(ai_probs.items())} if ai_probs else {}
    view["ai_ev"] = grader.expected_grading_ev(ai_probs, row, fee)
    return view


def submission(rows: list[dict], fee: float) -> dict:
    """What the cards that are marked to be sent in for grading come to (``triage`` says "submit").

    ``graded_value`` takes every card in the grade that grading it is judged by; a card without
    a price for such a grade counts as what it sells for ungraded, so it only costs its fee.
    ``net`` is what is left of that after the cards' ungraded prices and the fees.
    """
    cards = [row for row in rows if (row.get(TRIAGE_COLUMN) or "") == "submit"]
    raw = sum(prices._price(row, "price_ungraded") for row in cards)
    graded = sum(judged[1] if (judged := prices.judged_grade(row)) else prices._price(row, "price_ungraded")
                 for row in cards)
    return {"cards": len(cards), "fees": money(len(cards) * fee), "raw_value": money(raw),
            "graded_value": money(graded), "net": money(graded - raw - len(cards) * fee)}


def cards_of(number: int) -> str:
    """ "1 card", "2 cards": how the app says how many cards something is about."""
    return f"{number} card" if number == 1 else f"{number} cards"


def notify(title: str, text: str) -> None:
    """Have the Mac show a notification, with a sound. Does nothing elsewhere, or when that fails."""
    if sys.platform != "darwin" or shutil.which("osascript") is None:
        return
    # the text is handed over as an argument, not as part of the script: it holds names that the model read
    script = ('on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv) sound name "Glass"\n'
              'end run')
    try:
        subprocess.run(["osascript", "-e", script, title, text], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


class LibraryLock:
    """One change to the catalogue at a time: among the app's requests and jobs, and among programs.

    The app is not the only one that writes to a library (see ``capture.catalogue_lock``).
    """

    def __init__(self, library: Path):
        self.library = library
        self._threads = threading.RLock()
        self._entered = threading.local()

    def __enter__(self) -> None:
        self._threads.acquire()
        files = capture.catalogue_lock(self.library)
        try:
            files.__enter__()
        except BaseException:
            self._threads.release()
            raise
        self._entered.stack = [*getattr(self._entered, "stack", []), files]

    def __exit__(self, *error) -> None:
        self._entered.stack.pop().__exit__(*error)
        self._threads.release()


def clean_field(field: str, value: object) -> str:
    """A value that was typed into the app, as the catalogue stores it. Raises ApiError when it is not valid."""
    text = " ".join(str(value if value is not None else "").split())
    if len(text) > MAX_FIELD_LENGTH:
        raise ApiError(f"{field}: at most {MAX_FIELD_LENGTH} characters")
    if not text:
        if field == "status":
            raise ApiError("status: ok or needs_review")
        return ""
    if field == "own_grade":
        if not text.isdigit() or int(text) not in GRADES:
            raise ApiError(f"own grade: a whole number from {GRADES[0]} to {GRADES[-1]}")
        return str(int(text))
    if field == "value" or field in prices.PRICE_FIELDS:
        try:
            amount = float(text.replace(",", "").lstrip("$"))
        except ValueError:
            amount = -1
        if not 0 <= amount < 1e9:
            raise ApiError(f"{field.replace('_', ' ')}: an amount such as 12.50")
        return f"{amount:.2f}"
    if field == "year" and not re.fullmatch(r"(18|19|20)\d\d", text):
        raise ApiError("year: four digits, such as 1981")
    if field == "status" and text not in (capture.STATUS_OK, capture.STATUS_REVIEW):
        raise ApiError("status: ok or needs_review")
    if field == duplicates.DUPLICATE_COLUMN and text not in (duplicates.RESCAN, duplicates.COPY):
        raise ApiError("duplicate: rescan, copy or nothing")
    if field == KEPT_APART_COLUMN and text != "yes":
        raise ApiError("kept apart: yes or nothing")
    if field == TRIAGE_COLUMN:
        lowered = text.lower()
        if lowered not in TRIAGE_VALUES:
            raise ApiError("triage: evaluate, submit, pass or nothing")
        return lowered
    # a team and a position are kept in one form, however they are typed ("Cubs", "Shortstop")
    if field == "team":
        return identify.team_name(text)
    if field == "player_position":
        return identify.position_name(text) or text
    return text.upper() if field in ("player", "brand", "card_number") else text


# what is worked out from the images of a card about its condition, and the grade that all of it allows
# (what the page shows as "looks 8": see ``prices.scan_grade``)
MEASURE_COLUMNS = [*assess.CENTERING_COLUMNS, *condition.CONDITION_COLUMNS, prices.SCAN_GRADE_COLUMN]


def is_stale(row: dict) -> bool:
    """Whether a card was measured before the corners of its front were counted (see ``condition.corners_seen``).

    Its grade may then rest on corners that no scan showed: it is to be measured again.
    """
    return not row.get("corners_seen") and any(row.get(column) for column in MEASURE_COLUMNS)


def _front_centring(front: Image.Image, cut_off: bool) -> Centering | None:
    return measure_centering_of(front, scan_start(front) if cut_off else "")


def measured_row(library: Path, row: dict, rescans: tuple[dict, ...] = ()) -> dict:
    """The centring and condition columns of a card, from its images. Empty when they cannot be opened.

    A card whose scans may not show the edge that went into the scanner first (see
    ``capture.NOTE_CUT_OFF``) is measured without that edge: its border is made up from the
    others where the design is known, and its two corners are left out. ``rescans`` are other
    scans of the same card: they are measured with it, so that what one scan does not show is
    taken from another (see ``condition.assess_scans``).
    """
    dpi = float(row.get("dpi") or 0) or None
    opened: list[Image.Image] = []
    try:
        card_scans, centrings = [], []
        for scan in (row, *rescans):
            cut_off = capture.is_cut_off(scan)
            if not scan.get("front_file") or not (library / scan["front_file"]).is_file():
                if scan is row:
                    return {}
                continue
            front = Image.open(library / scan["front_file"])
            opened.append(front)
            resolution = float(scan.get("dpi") or 0) or scans.stated_dpi(front) or 300.0
            if scan is row and dpi is None:
                dpi = resolution
            back = None
            if scan.get("back_file") and (library / scan["back_file"]).is_file():
                back = Image.open(library / scan["back_file"])
                opened.append(back)
            centring = _front_centring(front, cut_off)
            # (every scan's borders in the pixels of the card's own scan)
            base_dpi = dpi or 300.0
            centrings += [centring.scaled(base_dpi / resolution)] if centring else []
            card_scans.append((front, back, cut_off, centring, resolution))
        centring = combined(centrings)
        columns = {} if centring is None else {
            "centering_left_right": centring.left_right, "centering_top_bottom": centring.top_bottom,
            "centering_worst": f"{centring.worst:.0f}"}
        return columns | condition.assess_scans(card_scans, dpi or 300.0).columns()
    except (OSError, ValueError):
        return {}
    finally:
        for image in opened:
            image.close()


def same_card(rows: list[dict]) -> dict[str, list[dict]]:
    """For every card that was scanned more than once: all its scans, by the id of each of them.

    A scan that was said to be a rescan belongs to the card that it is a rescan of.
    """
    groups: dict[str, list[dict]] = {}
    for row in rows:
        rescan = row.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN and row.get(duplicates.SAME_AS_COLUMN)
        groups.setdefault(row[duplicates.SAME_AS_COLUMN] if rescan else row["card_id"], []).append(row)
    return {row["card_id"]: group for group in groups.values() if len(group) > 1 for row in group}


def measure_centering(library: Path, rows: list[dict], catalogue: list[dict] | None = None,
                      stop=None, on_progress=None) -> int:
    """Fill in the centring and the condition of the rows from their images. Returns how many could be centred.

    With the ``catalogue`` that the rows are of, a card that was scanned more than once is
    measured on all its scans together (see ``same_card``).
    """
    groups = same_card(catalogue) if catalogue else {}
    together: dict[tuple, dict] = {}   # what the scans of a card show together is the same for each of them
    measured = 0
    total = len(rows)
    for index, row in enumerate(rows, start=1):
        if stop is not None and stop():
            break
        row.update(dict.fromkeys(MEASURE_COLUMNS, ""))
        if row.get("front_file"):
            others = tuple(other for other in groups.get(row["card_id"], []) if other["card_id"] != row["card_id"])
            if others:
                scan_ids = tuple(sorted(scan["card_id"] for scan in (row, *others)))
                if scan_ids not in together:
                    together[scan_ids] = measured_row(library, row, others)
                row.update(together[scan_ids])
            else:
                row.update(measured_row(library, row))
            row[prices.SCAN_GRADE_COLUMN] = str(prices.scan_grade(row) or "")
            measured += bool(row["centering_worst"])
        if on_progress is not None:
            on_progress(index, total)
    return measured


def borders_apart(library: Path, row: dict, earlier: dict) -> float | None:
    """How far apart the borders of two scans are (millimetres): of two scans of one card, hardly at all.

    The borders that both scans show are compared, on the front and on the back: not the one at
    which a scan began, when it may not show that edge. None when fewer than two can be compared.
    """
    found = []
    for side in ("front", "back"):
        seen = []
        for scan in (row, earlier):
            try:
                with Image.open(library / scan[f"{side}_file"]) as image:
                    start = scan_start(image) if capture.is_cut_off(scan) else ""
                    seen.append((measure_centering_of(image, start), start, float(scan.get("dpi") or 0) or 300.0))
            except (OSError, ValueError, KeyError):
                seen.append((None, "", 300.0))
        if all(centring is not None for centring, _, _ in seen):
            (first, first_start, first_dpi), (second, second_start, second_dpi) = seen
            found += [abs(getattr(first, name) / first_dpi - getattr(second, name) / second_dpi) * 25.4
                      for name in ("left", "right", "top", "bottom") if name not in (first_start, second_start)]
    return float(sum(found) / len(found)) if len(found) >= 2 else None


def sides_changed(row: dict, read_again: bool) -> None:
    """Forget what was worked out from the images of a card whose front and back have changed places.

    ``read_again`` also forgets what the model read on the card, so that it is read once more.
    """
    row.update(dict.fromkeys([duplicates.FINGERPRINT_COLUMN, duplicates.SAME_AS_COLUMN, duplicates.DUPLICATE_COLUMN,
                              *MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS], ""))
    if read_again and (row.get("card_code") or row.get("identify_note")):
        row.update(dict.fromkeys([*identify.IDENTITY_COLUMNS, identify.ALERT_COLUMN], ""))
        prices.forget_prices(row)


def fix_sides(library: Path, rows: list[dict]) -> int:
    """Put the cards whose images are the wrong way round right (see ``capture.fix_sides``). Returns how many.

    Their centring is left to be measured again. When it fails halfway, the rows of the cards whose
    images did change places are still put in order: what was worked out from those images is of
    the wrong side.
    """
    swapped: list[dict] = []
    try:
        capture.fix_sides(library, rows, swapped)
    finally:
        for row in swapped:
            sides_changed(row, read_again=True)
    if swapped:
        duplicates.mark_look_alikes(library, rows, again=True)
        duplicates.mark_same_codes(rows)
    return len(swapped)


def list_failed_scans(library: Path) -> list[dict]:
    """Saved scan folders under ``<library>/failed_scans`` that can be re-imported."""
    root = library / capture.FAILED_SCANS_DIR
    if not root.is_dir():
        return []
    found = []
    for path in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not path.is_dir():
            continue
        pages = [p for p in path.iterdir() if p.is_file() and p.suffix.lower() in scans.SCAN_SUFFIXES]
        if pages:
            meta = capture._load_failed_meta(library, path)
            default_batch = re.sub(r"-\d{8}-\d{6}$", "", path.name)
            found.append({"name": path.name, "pages": len(pages), "batch": default_batch, "dpi": meta.get("dpi")})
    return found


def known_uploads(library: Path) -> list[dict]:
    """The uploads that a library has taken in (see ``UPLOADS_FILE``), the oldest first; none without such a file."""
    try:
        stored = json.loads((library / UPLOADS_FILE).read_text())
    except (OSError, ValueError):
        return []
    uploads = stored.get("uploads") if isinstance(stored, dict) else None
    return [upload for upload in uploads or [] if isinstance(upload, dict) and isinstance(upload.get("id"), str)]


def remember_upload(library: Path, upload_id: str, batch: str, cards: int) -> None:
    """Note that the cards of an upload are in the library, so that it is not added again when it comes again."""
    uploads = [upload for upload in known_uploads(library) if upload["id"] != upload_id]
    uploads.append({"id": upload_id, "batch": batch, "cards": cards,
                    "added_at": datetime.datetime.now().isoformat(timespec="seconds")})
    temporary = library / (UPLOADS_FILE + ".tmp")
    temporary.write_text(json.dumps({"uploads": uploads[-UPLOADS_KEPT:]}, indent=1) + "\n")
    temporary.replace(library / UPLOADS_FILE)


class Job:
    """A step that runs in the background: one at a time in each lane (see ``SCAN_LANE``)."""

    _numbers = itertools.count(1)

    def __init__(self, name: str, writes_catalogue: bool, upload_id: str = "", lane: str = WORK_LANE,
                 kind: str = "tool", automatic: bool = False):
        self.number = next(self._numbers)
        self.name = name
        self.writes_catalogue = writes_catalogue
        # the name that the phone gave the upload that this job takes in; empty for any other job
        self.upload_id = upload_id
        self.lane = lane
        # what the job is: "scan", "import" or "upload" in the scan lane; in the work lane "pipeline" (the
        # cards that wait are worked through: see ``CardApp._work_through``) or "tool" (a tool of Tools)
        self.kind = kind
        # whether the app started it by itself, behind the scenes: nobody pressed a button for it
        self.automatic = automatic
        # how far the job is: the step that it is at (see ``STEP_MEASURE``), and how many of that step's
        # cards are done. A job that does not count has no total
        self.step = ""
        self.done = self.total = 0
        self.started_at = datetime.datetime.now().isoformat(timespec="seconds")
        self.finished_at = ""
        self.finished = 0.0   # when it ended, to tell which of two jobs ended last
        self.state = "running"
        self.message = ""
        # what went wrong in a job that went on all the same and finished (cards that could not be read,
        # say): the page shows such a job as a warning, not as done
        self.problem = ""
        self.log: list[str] = []
        self.process: subprocess.Popen | None = None
        self.cancelled = False
        # a job that looks at this now and then can be stopped; ``stoppable`` says that it does
        self.stop = threading.Event()
        self.stoppable = False

    def say(self, line: str) -> None:
        self.log.append(line)
        del self.log[:-JOB_LOG_LINES]

    def went_wrong(self, problem: str) -> None:
        """Note that a part of the job failed (see ``problem``)."""
        self.problem = "; ".join(filter(None, [self.problem, problem]))

    def at(self, step: str, done: int = 0, total: int = 0) -> None:
        """Note the step that the job is at, and how many of its cards are done."""
        self.step, self.done, self.total = step, done, total

    def ended(self, state: str, message: str) -> None:
        self.message, self.state = message, state
        self.finished = time.monotonic()
        self.finished_at = datetime.datetime.now().isoformat(timespec="seconds")

    def as_dict(self) -> dict:
        return {"number": self.number, "name": self.name, "state": self.state, "message": self.message,
                "problem": self.problem, "log": self.log[-JOB_LOG_LINES:],
                "cancellable": (self.process is not None or self.stoppable) and self.state == "running",
                "lane": self.lane, "kind": self.kind, "automatic": self.automatic,
                "step": self.step, "done": self.done, "total": self.total,
                "started_at": self.started_at, "finished_at": self.finished_at,
                **({"upload_id": self.upload_id} if self.upload_id else {})}


class _EndpointMonitor:
    """Thread-safe cached health monitor for a remote HTTP server (card reader or AI grader)."""

    def __init__(self, initial: dict) -> None:
        self._template = dict(initial)
        self._state = dict(initial)
        self._key: tuple = ()
        self._asked = 0.0
        self._asking = False
        self._lock = threading.Lock()

    def snapshot(self, key: tuple, base: dict, probe_fn, *, refresh: bool = False) -> dict:
        with self._lock:
            if self._key != key:
                self._key = key
                self._state = dict(self._template) | base | {"reachable": None, "detail": "", "checked_at": ""}
                self._asked = 0.0
            stale = time.monotonic() - self._asked > READER_CHECK_EVERY_SECONDS
            ask_behind = not refresh and not self._asking and (self._state["reachable"] is None or stale)
            if ask_behind:
                self._asking = True
        if refresh:
            self._run(key, probe_fn)
        elif ask_behind:
            threading.Thread(target=self._run, args=(key, probe_fn), daemon=True).start()
        with self._lock:
            return dict(self._state)

    def _run(self, key: tuple, probe_fn) -> None:
        try:
            updates = probe_fn()
        except Exception as error:   # noqa: BLE001 - whatever it is, the server was not found to answer
            updates = {"reachable": False, "detail": f"{type(error).__name__}: {error}"}
        with self._lock:
            self._asking = False
            if self._key == key:
                self._state |= updates | {"checked_at": datetime.datetime.now().isoformat(timespec="seconds")}
                self._asked = time.monotonic()


class CardApp:
    """The app's state: its library and the job that is running."""

    def __init__(self, library: Path, url: str = identify.DEFAULT_URL,
                 grader_url: str = grader.DEFAULT_GRADER_URL):
        self.library = library
        self.url = url   # the model server(s) that read the cards, until the library's settings name others
        self.grader_url = grader_url
        # the job of each lane: the one that is running there, or the last that did (see ``SCAN_LANE``)
        self.jobs: dict[str, Job | None] = dict.fromkeys(LANES)
        # The cards that wait to be measured, read, priced and graded are worked through in the work lane
        # (see ``_work_through``). These say what is known of that between its goes:
        self._pipeline_lock = threading.Lock()
        # the cards that came in since the last go took them along, with the box of each: only they are
        # named as cards to set aside
        self._new_cards: dict[str, str] = {}
        # when the cards that wait are tried again by themselves (``time.monotonic``), and how long the
        # pause before that is: it grows while go after go gets nowhere
        self._retry_at: float | None = None
        self._retry_pause = PIPELINE_RETRY_SECONDS or 0.0
        # the cards that a step could do nothing with since the app was started: they do not wait for it
        self._gave_up: dict[str, set[str]] = {STEP_MEASURE: set(), STEP_GRADE: set()}
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._watcher: threading.Thread | None = None
        self.lock = LibraryLock(library)
        self._thumbnails: dict[tuple, bytes] = {}
        self._thumbnails_lock = threading.Lock()
        self._reader_monitor = _EndpointMonitor({"url": "", "model": ""})
        # the reader (its address and model) that was found to take questions and answer none
        self._reader_silent: tuple[str, str] | None = None
        self._grader_monitor = _EndpointMonitor({
            "url": "", "model": grader.DEFAULT_GRADER_MODEL, "temperature": None, "epoch": None, "best_val_mae": None,
        })
        # the set lists and prices as the phone keeps them (see ``guide``): what they were made from, the
        # answer and its version
        self._guide: tuple[tuple, bytes, str] | None = None
        self._guide_lock = threading.Lock()

    def settings(self) -> dict:
        """The library's settings (see ``load_settings``)."""
        return load_settings(self.library, self.url, self.grader_url)

    @property
    def job(self) -> Job | None:
        """The one job to show to an app that knows of one only: a running one, else the one that ended last.

        Of two that are running it is the one of the scan lane: that is the one that was asked for.
        What the app does by itself behind the scenes is not shown as running: such an app takes
        a running job to mean that nothing else can be started (the phone would hold back its
        uploads until the cards of the last one were read), and that is no longer so.
        """
        jobs = [job for job in (self.jobs[lane] for lane in LANES) if job is not None]
        running = [job for job in jobs if job.state == "running" and not job.automatic]
        ended = [job for job in jobs if job.state != "running"]
        return running[0] if running else max(ended, key=lambda job: job.finished, default=None)

    def running(self, lane: str) -> Job | None:
        """The job that is running in a lane, if one is."""
        job = self.jobs[lane]
        return job if job is not None and job.state == "running" else None

    # ---- the card reader and AI grader servers

    def reader_state(self, refresh: bool = False) -> dict:
        """What is known of the card reader: its address and model, and whether it answers."""
        settings = self.settings()
        url, model = settings[READER_URL], settings[READER_MODEL]

        def probe() -> dict:
            reachable, detail = identify.check_reader(url, model)
            # A reader may say that it is there and answer no question (its model has stopped). Whoever
            # wants to know now is told whether it answers one; and once it was found not to, it is asked
            # a question every time, until it answers again
            if reachable and (refresh or self._reader_silent == (url, model)):
                answers, said = identify.check_reader_answers(url, model)
                self._reader_silent = None if answers else (url, model)
                if not answers:
                    reachable, detail = False, said
            return {"reachable": reachable, "detail": detail}

        return self._reader_monitor.snapshot((url, model), {"url": url, "model": model}, probe, refresh=refresh)

    def grader_state(self, refresh: bool = False) -> dict:
        """What is known of the ConvNeXt-V2 AI grader: its address, model metadata, and health."""
        url = self.settings()[GRADER_URL]

        def probe() -> dict:
            try:
                health = grader.fetch_health(url)
            except grader.GraderError as error:
                return {"reachable": False, "detail": str(error)}
            model = str(health.get("model") or grader.DEFAULT_GRADER_MODEL)
            device = str(health.get("device") or "gpu")
            temp = health.get("temperature")
            mae = health.get("best_val_mae")
            extras = [device]
            if temp is not None:
                extras.append(f"T={temp}")
            if mae is not None:
                extras.append(f"val MAE {mae}")
            return {
                "reachable": True,
                "model": model,
                "detail": f"{model} on {url.rstrip('/')} ({', '.join(extras)})",
                "temperature": temp,
                "epoch": health.get("epoch"),
                "best_val_mae": mae,
            }

        return self._grader_monitor.snapshot((url,), {"url": url, "model": grader.DEFAULT_GRADER_MODEL},
                                             probe, refresh=refresh)

    # ---- what the phone keeps for when the Mac is out of reach

    def guide(self) -> tuple[bytes, str]:
        """The set lists with their prices as the phone keeps them (see ``offline.guide_export``), and their version.

        They are made again only when a file that they come from has changed: the app's state
        names their version every few seconds.
        """
        made_from = offline.signature(self.library)
        with self._guide_lock:
            if self._guide is None or self._guide[0] != made_from:
                try:
                    export = offline.guide_export(self.library)
                except (pricedb.PriceDbError, prices.PriceError) as error:
                    raise ApiError(str(error), HTTPStatus.INTERNAL_SERVER_ERROR) from error
                self._guide = (made_from, json.dumps(export, separators=(",", ":")).encode(), export["version"])
            return self._guide[1], self._guide[2]

    def guide_version(self) -> str:
        """The version of the set lists and prices that ``/api/guide`` hands out; empty when they cannot be made."""
        try:
            return self.guide()[1]
        except (ApiError, OSError):
            return ""

    # ---- what the app shows

    def state(self) -> dict:
        _, rows = read_catalogue(self.library)
        settings, places = self.settings(), load_places(rows)
        kept = [row for row in rows if row.get(duplicates.DUPLICATE_COLUMN) != duplicates.RESCAN]
        finest = finest_scans(rows)
        try:
            held = sets.inventory(rows, sets.load_checklist(self.library))
        except sets.SetError:
            held = []
        try:
            db_stats = pricedb.stats(self.library)
        except pricedb.PriceDbError:
            db_stats = {"sets": 0, "guide_rows": 0, "checklist_rows": 0, "psa8_rows": 0, "has_token": False,
                        "last_import": ""}
        return {
            "library": str(self.library.resolve()),
            "cards": [card_view(row, settings, places, finest) for row in rows],
            "settings": settings,
            # whether the card reader and AI grader answer, as last found
            "reader": self.reader_state(),
            "grader": self.grader_state(),
            # what the library holds (a rescan is no further card), and what the cards to send in come to
            "totals": {"cards": len(kept), "value": money(sum(worth(row) for row in kept))},
            "submission": submission(kept, settings["fee"]),
            # cards whose grade from the scan may rest on corners that no scan showed: measure them again
            "stale_measurements": sum(is_stale(row) for row in rows),
            # what the library holds of every set that it has cards of, and what is missing
            "sets": held,
            "price_db": db_stats,
            # which set lists and prices ``/api/guide`` has: the phone asks for them again when this changes
            "guide_version": self.guide_version(),
            # the job of each lane, and the cards that wait to be measured, read and graded behind the scenes
            "jobs": self.jobs_view(),
            "queue": self.queue_state(rows, settings),
            # (for an app that knows of one job only)
            "job": self.job.as_dict() if self.job else None,
            "scanner": shutil.which("scanimage") is not None or capture.sane_client.find_libsane() is not None,
            "failed_scans": list_failed_scans(self.library),
            # whether this computer can show a notification of cards to set aside (see ``notify``)
            "can_notify": sys.platform == "darwin" and shutil.which("osascript") is not None,
            # what the app was started with: the reader's address and model are the library's settings now
            "defaults": {"resolution": capture.DEFAULT_RESOLUTION, "url": self.url,
                         "model": identify.DEFAULT_MODEL, "grader_url": self.grader_url,
                         "grader_model": grader.DEFAULT_GRADER_MODEL},
        }

    def jobs_view(self) -> dict:
        """The job of each lane as the apps get it: the one that is running there, or the last that did."""
        return {lane: job.as_dict() if (job := self.jobs[lane]) else None for lane in LANES}

    def waiting(self, rows: list[dict]) -> dict[str, list[dict]]:
        """The cards that wait for each step that is done behind the scenes: to be measured, read and graded.

        A card that a step could do nothing with (an image that cannot be opened, say) does not
        wait for it again until the app is started anew, or the step is run by hand.
        """
        gave_up_measuring, gave_up_grading = self._gave_up[STEP_MEASURE], self._gave_up[STEP_GRADE]
        return {
            STEP_MEASURE: [row for row in rows if row.get("front_file") and not row.get("corners_seen")
                           and row["card_id"] not in gave_up_measuring],
            STEP_READ: [row for row in rows if is_unread(row)],
            STEP_GRADE: [row for row in rows if row.get("front_file")
                         and row.get(duplicates.DUPLICATE_COLUMN) != duplicates.RESCAN
                         and not (row.get("ai_grade") and row.get("ai_probs"))
                         and row["card_id"] not in gave_up_grading],
        }

    def queue_state(self, rows: list[dict] | None = None, settings: dict | None = None) -> dict:
        """How the cards that wait stand: how many wait for which step, and what becomes of them.

        ``state`` says it in a word: "running" while they are worked through, "waiting" when a
        model server that they need does not answer (``blocked`` says which, and ``retry_in`` in
        how many seconds it is asked again), "paused" when the library is set not to go on by
        itself, and "idle" when no card waits. While they are worked through, ``step`` is the
        step that it is at, with how many of its cards are done.
        """
        if rows is None:
            _, rows = read_catalogue(self.library)
        settings = settings or self.settings()
        waiting = self.waiting(rows)
        counts = {step: len(cards) for step, cards in waiting.items()}
        cards = len({row["card_id"] for step_cards in waiting.values() for row in step_cards})
        blocked = []
        reader, grader_now = self.reader_state(), self.grader_state()
        if counts[STEP_READ] and reader["reachable"] is False:
            blocked.append({"step": STEP_READ, "reason": "the card reader does not answer"})
        if counts[STEP_GRADE] and grader_now["reachable"] is False:
            blocked.append({"step": STEP_GRADE, "reason": "the AI grader does not answer"})
        job = self.running(WORK_LANE)
        at_work = job is not None and job.kind == "pipeline"
        with self._pipeline_lock:
            retry_in = None if self._retry_at is None else max(0, round(self._retry_at - time.monotonic()))
            new = len(self._new_cards)
        # a step that is blocked leaves its cards waiting; the others are done as they come
        open_steps = sum(counts[step] for step in counts if step not in {entry["step"] for entry in blocked})
        if at_work:
            state = "running"
        elif not cards:
            state = "idle"
        elif not settings["auto"]:
            state = "paused"
        else:
            state = "waiting" if blocked and not open_steps and not new else "queued"
        return {"auto": bool(settings["auto"]), "state": state, "waiting": counts, "cards": cards,
                "step": job.step if at_work else "", "done": job.done if at_work else 0,
                "total": job.total if at_work else 0, "blocked": blocked,
                "retry_in": retry_in if state in ("waiting", "queued") else None}

    def list_scanners(self) -> dict:
        """Installed status of SANE scanning and any connected SANE scanners."""
        installed = shutil.which("scanimage") is not None or capture.sane_client.find_libsane() is not None
        return {"installed": installed, "scanners": capture.list_scanners()}

    def ping(self, auth_required: bool = False) -> dict:
        """Lightweight health/discovery payload used by the Mac and iOS apps."""
        _, rows = read_catalogue(self.library)
        resolved = self.library.resolve()
        return {
            "ok": True,
            "app": "card-grading",
            "version": 1,
            "library_name": resolved.name,
            "library": str(resolved),
            "host": socket.gethostname(),
            "cards": sum(1 for row in rows if row.get(duplicates.DUPLICATE_COLUMN) != duplicates.RESCAN),
            "scanner": shutil.which("scanimage") is not None or capture.sane_client.find_libsane() is not None,
            "auth_required": auth_required,
        }

    def upload_cards(self, options: dict) -> dict:
        """Import base64-encoded front/back card images uploaded from iOS or Mac.

        With an ``upload_id`` (a name that the sender gave this upload), the upload is taken in
        once: when its cards are in the library already, the answer says so (``already_added``)
        and no job is started; when the job that takes it in is still running, the answer is
        that job. So an upload whose answer was lost can be sent again.
        """
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
        upload_id = options.get("upload_id") or ""
        if not isinstance(upload_id, str) or (upload_id and not _UPLOAD_ID_RE.fullmatch(upload_id)):
            raise ApiError("upload_id: letters, digits, '-', '_' and '.', 100 at most")
        if upload_id:
            earlier = next((upload for upload in known_uploads(self.library) if upload["id"] == upload_id), None)
            if earlier is not None:
                number = earlier.get("cards")
                return {"already_added": True, "upload_id": upload_id, "batch": earlier.get("batch") or "",
                        "cards": number if isinstance(number, int) else 0, "added_at": earlier.get("added_at") or "",
                        "message": "already added" + (f": {cards_of(number)}" if isinstance(number, int) else "")
                                   + (f" went into {earlier['batch']}" if earlier.get("batch") else "")
                                   + (f" at {earlier['added_at']}" if earlier.get("added_at") else "")}
            running = self.running(SCAN_LANE)
            if running and running.upload_id == upload_id:
                return running.as_dict()
        raw_cards = options.get("cards")
        if not isinstance(raw_cards, list) or not raw_cards:
            raise ApiError("cards: provide at least one card image to upload")
        if len(raw_cards) > MAX_UPLOAD_CARDS:
            raise ApiError(f"cards: at most {MAX_UPLOAD_CARDS} cards per upload")

        def decode_image(encoded: object, label: str) -> bytes:
            if not isinstance(encoded, str) or not encoded.strip():
                raise ApiError(f"{label}: image data is required")
            text = encoded.strip()
            if "," in text and text[:40].lower().startswith("data:"):
                text = text.split(",", 1)[1]
            try:
                raw = base64.b64decode(text, validate=True)
            except (binascii.Error, ValueError) as error:
                raise ApiError(f"{label}: invalid base64 image data") from error
            try:
                with Image.open(io.BytesIO(raw)) as img:
                    normalized = ImageOps.exif_transpose(img).convert("RGB")
                    dpi = img.info.get("dpi")
                    out = io.BytesIO()
                    normalized.save(out, "JPEG", quality=95, **({"dpi": dpi} if dpi else {}))
                    return out.getvalue()
            except (OSError, ValueError) as error:
                raise ApiError(f"{label}: unreadable image ({error})") from error

        decoded: list[tuple[bytes, bytes | None]] = []
        for idx, item in enumerate(raw_cards, start=1):
            if not isinstance(item, dict):
                raise ApiError(f"card {idx}: expected an object with 'front' image")
            front_bytes = decode_image(item.get("front"), f"card {idx} front")
            back_raw = item.get("back")
            back_bytes = decode_image(back_raw, f"card {idx} back") if back_raw else None
            decoded.append((front_bytes, back_bytes))

        single_sided = bool(options.get("single_sided")) or all(back is None for _, back in decoded)

        def work(job: Job) -> str:
            job.stoppable = True
            job.say(f"Importing {cards_of(len(decoded))} uploaded to {batch} ...")
            with tempfile.TemporaryDirectory() as temporary:
                folder = Path(temporary)
                for idx, (front_bytes, back_bytes) in enumerate(decoded, start=1):
                    (folder / f"card_{idx:04d}.jpg").write_bytes(front_bytes)
                    if back_bytes is not None and not single_sided:
                        (folder / f"card_{idx:04d}_b.jpg").write_bytes(back_bytes)
                rows = capture.import_folder(
                    folder, self.library, batch, single_sided=single_sided,
                    stop_event=job.stop,
                    on_progress=lambda done, total, _: self._cropping(job, done, total))
            if upload_id and rows:
                # the cards are in the library from here on, whatever becomes of reading and pricing them
                with self.lock:
                    remember_upload(self.library, upload_id, rows[0]["batch"], len(rows))
            return self._added(rows, bool(options.get("second_look")))
        return self.start(f"Upload into {batch}", work, writes_catalogue=False, upload_id=upload_id,
                          lane=SCAN_LANE, kind="upload")

    def _require_idle_writer(self) -> None:
        for lane in LANES:
            job = self.running(lane)
            if job is not None and job.writes_catalogue:
                raise ApiError(f"Wait until '{job.name}' has finished: it is working on the catalogue",
                               HTTPStatus.CONFLICT)

    def _check_sets(self) -> int:
        """Hold every card in the catalogue against its set checklist and watchlist. Returns rows updated."""
        with self.lock:
            columns, rows = read_catalogue(self.library)
            changed = sets.check_rows(rows, sets.load_checklist(self.library),
                                      identify.load_watchlist(self.library))
            if changed:
                write_catalogue(self.library, columns, rows)
            return changed

    def image(self, relative: str, width: int | None) -> tuple[bytes, str]:
        """An image of the library (made ``width`` pixels wide at most), and a tag that changes when the file does."""
        images = (self.library / "images").resolve()
        path = (self.library / relative).resolve()
        if not path.is_relative_to(images) or path.suffix.lower() != ".jpg" or not path.is_file():
            raise ApiError("No such image", HTTPStatus.NOT_FOUND)
        tag = f'"{path.stat().st_mtime_ns}-{width or 0}"'
        if not width:
            return path.read_bytes(), tag
        key = (str(path), tag)
        with self._thumbnails_lock:
            cached = self._thumbnails.get(key)
        if cached is not None:
            return cached, tag
        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((width, width * 3))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=85)
        data = buffer.getvalue()
        with self._thumbnails_lock:
            if len(self._thumbnails) >= THUMBNAIL_CACHE_SIZE:
                self._thumbnails.clear()
            self._thumbnails[key] = data
        return data, tag

    def corner_image(self, card_id: str, side: str, corner: str) -> tuple[bytes, str]:
        """A crisp 22% square corner loupe crop from a card's full-res image, ETag-cached."""
        if side not in ("front", "back"):
            raise ApiError("side: front or back")
        if corner not in ("tl", "tr", "bl", "br"):
            raise ApiError("corner: tl, tr, bl or br")
        _, rows = read_catalogue(self.library)
        row = next((other for other in rows if other["card_id"] == card_id), None)
        if row is None:
            raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
        relative = row.get(f"{side}_file") or ""
        if not relative:
            raise ApiError(f"Card {card_id} has no {side} image", HTTPStatus.NOT_FOUND)
        images = (self.library / "images").resolve()
        path = (self.library / relative).resolve()
        if not path.is_relative_to(images) or not path.is_file():
            raise ApiError("No such image", HTTPStatus.NOT_FOUND)
        tag = f'"{path.stat().st_mtime_ns}-corner-{corner}"'
        key = (str(path), tag)
        with self._thumbnails_lock:
            cached = self._thumbnails.get(key)
        if cached is not None:
            return cached, tag
        with Image.open(path) as image:
            rgb = image.convert("RGB")
            w, h = rgb.size
            size = max(1, min(w, h, round(min(w, h) * CORNER_CROP_FRACTION)))
            boxes = {
                "tl": (0, 0, size, size),
                "tr": (w - size, 0, w, size),
                "bl": (0, h - size, size, h),
                "br": (w - size, h - size, w, h),
            }
            crop = rgb.crop(boxes[corner])
            buffer = io.BytesIO()
            crop.save(buffer, "JPEG", quality=92)
        data = buffer.getvalue()
        with self._thumbnails_lock:
            if len(self._thumbnails) >= THUMBNAIL_CACHE_SIZE:
                self._thumbnails.clear()
            self._thumbnails[key] = data
        return data, tag

    def _resolve_card_image(self, rows: list[dict], card_id: str, side: str) -> tuple[dict, Path]:
        safe_id = _safe_card_id(card_id)
        if side not in ("front", "back"):
            raise ApiError("side: front or back")
        row = next((other for other in rows if other["card_id"] == safe_id), None)
        if row is None:
            raise ApiError(f"No card {safe_id}", HTTPStatus.NOT_FOUND)
        relative = row.get(f"{side}_file") or ""
        if not relative:
            raise ApiError(f"Card {safe_id} has no {side} image", HTTPStatus.NOT_FOUND)
        images = (self.library / "images").resolve()
        path = (self.library / relative).resolve()
        if not path.is_relative_to(images) or not path.is_file():
            raise ApiError("No such image", HTTPStatus.NOT_FOUND)
        return row, path

    def inspect_card(self, card_id: str) -> dict:
        """Measure pixel border geometry and centering ratios on a card's front image."""
        _, rows = read_catalogue(self.library)
        row, path = self._resolve_card_image(rows, card_id, "front")
        with Image.open(path) as front:
            width, height = front.size
            start = scan_start(front) if capture.is_cut_off(row) else ""
            measured = measure_centering_of(front, start)
            if measured is not None:
                left_ratio = round(Centering._shares(measured.left, measured.right)[0], 1)
                top_ratio = round(Centering._shares(*measured._ends())[0], 1)
                return {
                    "measured": True,
                    "width": width,
                    "height": height,
                    "left": measured.left,
                    "right": measured.right,
                    "top": measured.top,
                    "bottom": measured.bottom,
                    "left_ratio": left_ratio,
                    "top_ratio": top_ratio,
                }
        return {"measured": False, "width": width, "height": height}

    def submission_csv(self) -> bytes:
        """Export all non-rescan cards triaged as ``submit`` as a PSA submission CSV."""
        _, rows = read_catalogue(self.library)
        fee = self.settings()["fee"]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=SUBMISSION_COLUMNS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            if row.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN:
                continue
            if (row.get(TRIAGE_COLUMN) or "") != "submit":
                continue
            scanned = prices.scan_grade(row)
            judged = prices.judged_grade(row)
            gain = prices.grading_gain(row, fee)
            writer.writerow({
                "card_id": row.get("card_id", ""),
                "batch": row.get("batch", ""),
                "year": row.get("year", ""),
                "brand": row.get("brand", ""),
                "card_number": row.get("card_number", ""),
                "player": row.get("player", ""),
                "scan_grade": "" if scanned is None else str(scanned),
                "centering_left_right": row.get("centering_left_right", ""),
                "centering_top_bottom": row.get("centering_top_bottom", ""),
                "price_ungraded": row.get("price_ungraded", ""),
                "judged_grade": str(judged[0]) if judged else "",
                "judged_price": f"{judged[1]:.2f}" if judged else "",
                "est_fee": f"{fee:.2f}",
                "est_net_gain": f"{gain:.2f}" if gain is not None else "",
                "note": row.get("note", ""),
            })
        return output.getvalue().encode("utf-8")

    # ---- changes to one card

    def _edit(self, card_id: str, change, new_code: bool = False) -> dict:
        """Apply ``change`` to the row of a card and save the catalogue. Returns the row.

        ``new_code`` says that the card's code may have changed, and with it which cards are the same.
        """
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((row for row in rows if row["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            before = same_card(rows)
            change(row)
            if new_code:
                duplicates.mark_same_codes(rows)
            after = same_card(rows)
            changed_groups = [other for other in rows
                              if [scan["card_id"] for scan in before.get(other["card_id"], [])]
                              != [scan["card_id"] for scan in after.get(other["card_id"], [])]]
            if changed_groups:
                measure_centering(self.library, changed_groups, rows)
            write_catalogue(self.library, columns, rows)
            return card_view(row, self.settings(), load_places(rows), finest_scans(rows))

    def update_card(self, card_id: str, changes: dict) -> dict:
        unknown = set(changes) - set(EDITABLE_FIELDS)
        if unknown or not changes:
            raise ApiError(f"Cannot change: {', '.join(sorted(unknown)) or 'nothing given'}")
        cleaned = {field: clean_field(field, value) for field, value in changes.items()}

        def change(row: dict) -> None:
            row.update(cleaned)
            if any(field in cleaned for field in prices.PRICE_FIELDS):
                # prices of your own are kept when the prices are looked up again
                entered = any(row.get(field) for field in prices.PRICE_FIELDS)
                row.update(price_product=prices.BY_HAND if entered else "", price_note="",
                           priced_at=datetime.date.today().isoformat() if entered else "")
            if any(field in cleaned for field in CODE_FIELDS):
                # it is another card now: the prices that were looked up were of the card it was taken for
                prices.forget_prices(row)
                # ... and reading the cards again leaves alone what you put right
                row[identify.READ_BY_COLUMN] = identify.BY_HAND
                row["card_code"] = identify.card_code(*(row.get(field) or "" for field in CODE_FIELDS))
                # the card has been looked at: what the model could not read no longer needs a look
                row["identify_note"] = "" if row["card_code"] else "year, maker, card number or player is missing"
                row[identify.ALERT_COLUMN] = (identify.alert_for(row, identify.load_watchlist(self.library))
                                              if row.get("player") else "")
                # Immediately look up the corrected card in the local price guide if present
                if row["card_code"] and not any(field in cleaned for field in prices.PRICE_FIELDS):
                    prices.price_row(row, self.library)
        return self._edit(card_id, change, new_code=any(field in cleaned for field in CODE_FIELDS))

    def device_read_card(self, card_id: str, reading: dict) -> dict:
        """Save an on-device (iPhone/Mac) fallback read for one card.

        Unlike ``update_card``, this marks ``read_by`` with the device name (never ``"hand"``),
        preserves an optional ``identify_note`` for uncertain matches, never overwrites a card
        already corrected by hand, and optionally turns scans upright in one atomic step.
        """
        allowed = (*CODE_FIELDS, "team", "player_position", "identify_note", "read_by",
                   "front_rotation", "back_rotation")
        unknown = set(reading) - set(allowed)
        if unknown or not reading:
            raise ApiError(f"Cannot apply device read: {', '.join(sorted(unknown)) or 'nothing given'}")

        cleaned: dict[str, str] = {}
        for field in (*CODE_FIELDS, "team", "player_position"):
            if field in reading:
                cleaned[field] = clean_field(field, reading[field])

        raw_note = reading.get("identify_note")
        note = ""
        if raw_note is not None:
            if not isinstance(raw_note, str):
                raise ApiError("identify_note: a text is expected")
            note = " ".join(raw_note.split())
            if len(note) > MAX_FIELD_LENGTH:
                raise ApiError(f"identify_note: at most {MAX_FIELD_LENGTH} characters")

        raw_by = reading.get("read_by")
        if raw_by is None or raw_by == "":
            read_by = "device"
        elif not isinstance(raw_by, str):
            raise ApiError("read_by: a text is expected")
        else:
            read_by = " ".join(raw_by.split())[:40] or "device"
        if read_by.lower() == identify.BY_HAND:
            read_by = "device"

        rotations: dict[str, int] = {}
        for side in ("front", "back"):
            key = f"{side}_rotation"
            if key in reading and reading[key] not in (None, "", 0, "0"):
                try:
                    deg = int(reading[key])
                except (TypeError, ValueError) as error:
                    raise ApiError(f"{key}: 0, 90, 180 or 270") from error
                if deg not in (0, 90, 180, 270):
                    raise ApiError(f"{key}: 0, 90, 180 or 270")
                if deg:
                    rotations[side] = deg

        rotated = False
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            if row.get(identify.READ_BY_COLUMN) == identify.BY_HAND:
                return card_view(row, self.settings(), load_places(rows), finest_scans(rows))

            for side, deg in rotations.items():
                rel = row.get(f"{side}_file") or ""
                if not rel:
                    continue
                path = self.library / rel
                if not path.is_file():
                    continue
                capture.keep_original(self.library, rel)
                with Image.open(path) as image:
                    dpi = image.info.get("dpi")
                    turned = image.rotate(-deg, expand=True)
                turned.save(path, quality=95, **({"dpi": dpi} if dpi else {}))
                rotated = True

            before = same_card(rows)
            old_code = row.get("card_code") or ""
            row.update(cleaned)
            row[identify.READ_BY_COLUMN] = read_by
            tidied = identify.tidy(row)
            if tidied:
                row.update(tidied)
            new_code = identify.card_code(*(row.get(field) or "" for field in CODE_FIELDS))
            row["card_code"] = new_code
            row["identify_note"] = note if note else ("" if new_code else "year, maker, card number or player is missing")
            row[identify.ALERT_COLUMN] = (identify.alert_for(row, identify.load_watchlist(self.library))
                                          if row.get("player") else "")
            if new_code != old_code:
                prices.forget_prices(row)
                if new_code:
                    prices.price_row(row, self.library)
            duplicates.mark_same_codes(rows)
            after = same_card(rows)
            to_measure = {other["card_id"] for other in rows
                          if [scan["card_id"] for scan in before.get(other["card_id"], [])]
                          != [scan["card_id"] for scan in after.get(other["card_id"], [])]}
            if rotated:
                to_measure.update(scan["card_id"] for scan in after.get(card_id, [row]))
            if to_measure:
                measure_centering(self.library, [other for other in rows if other["card_id"] in to_measure], rows)
            write_catalogue(self.library, columns, rows)
            if rotated:
                with self._thumbnails_lock:
                    self._thumbnails.clear()
            result = card_view(row, self.settings(), load_places(rows), finest_scans(rows))
        self._wake.set()
        return result

    def rotate_card(self, card_id: str, side: str, degrees: int) -> dict:
        """Turn an image of a card clockwise by a quarter, half or three-quarter turn."""
        if side not in ("front", "back") or degrees not in (90, 180, 270):
            raise ApiError("side: front or back; degrees: 90, 180 or 270")

        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((row for row in rows if row["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            if not row.get(f"{side}_file"):
                raise ApiError(f"The card has no {side} image")
            capture.keep_original(self.library, row[f"{side}_file"])
            path = self.library / row[f"{side}_file"]
            with Image.open(path) as image:
                dpi = image.info.get("dpi")
                turned = image.rotate(-degrees, expand=True)
            turned.save(path, quality=95, **({"dpi": dpi} if dpi else {}))
            # re-measure the card together with any rescans of it
            measure_centering(self.library, same_card(rows).get(card_id, [row]), rows)
            write_catalogue(self.library, columns, rows)
            return card_view(row, self.settings(), load_places(rows), finest_scans(rows))

    def swap_card(self, card_id: str) -> dict:
        """Make the back image of a card its front image and the other way round."""
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            try:
                capture.swap_sides(self.library, row)
            except capture.CaptureError as error:
                raise ApiError(str(error)) from error
            before = same_card(rows)
            sides_changed(row, read_again=False)
            row[capture.SIDES_COLUMN] = capture.SIDES_BY_HAND
            duplicates.mark_look_alikes(self.library, rows, again=True)
            duplicates.mark_same_codes(rows)
            after = same_card(rows)
            to_measure = {row["card_id"]}
            for group in (before.get(card_id, []), after.get(card_id, [])):
                to_measure.update(scan["card_id"] for scan in group)
            measure_centering(self.library, [other for other in rows if other["card_id"] in to_measure], rows)
            write_catalogue(self.library, columns, rows)
            return card_view(row, self.settings(), load_places(rows), finest_scans(rows))

    def measure_card(self, card_id: str) -> dict:
        """Re-measure the centring and condition of one card (together with any rescans of it)."""
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            measure_centering(self.library, same_card(rows).get(card_id, [row]), rows)
            write_catalogue(self.library, columns, rows)
            return card_view(row, self.settings(), load_places(rows), finest_scans(rows))

    def ai_grade_card(self, card_id: str) -> dict:
        """Run the ConvNeXt-V2 PSA 1-10 ordinal grader on one card and persist its prediction."""
        with self.lock:
            self._require_idle_writer()
            _, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            front_rel = (row.get("front_file") or "").strip()
            front_path = (self.library / front_rel) if front_rel else None
            if front_path is None or not front_path.is_file():
                raise ApiError("The card has no front image")
            back_rel = (row.get("back_file") or "").strip()
            back_path = (self.library / back_rel) if back_rel and (self.library / back_rel).is_file() else None
            grader_url = self.settings()[GRADER_URL]
        try:
            result = grader.grade_card_images(front_path, back_path, url=grader_url)
        except grader.GraderError as error:
            raise ApiError(str(error), HTTPStatus.BAD_GATEWAY) from error
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            grader.apply_grade_to_row(row, result)
            write_catalogue(self.library, columns, rows)
            return card_view(row, self.settings(), load_places(rows), finest_scans(rows))

    def delete_card(self, card_id: str) -> dict:
        """Remove a card from the catalogue and delete its images."""
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            before = same_card(rows)
            remaining = [other for other in rows if other["card_id"] != card_id]
            for other in remaining:
                if other.get(duplicates.SAME_AS_COLUMN) == card_id:
                    other[duplicates.SAME_AS_COLUMN] = ""
                    other[duplicates.DUPLICATE_COLUMN] = ""
            duplicates.mark_same_codes(remaining)
            after = same_card(remaining)
            affected = [other for other in remaining
                        if [scan["card_id"] for scan in before.get(other["card_id"], [])]
                        != [scan["card_id"] for scan in after.get(other["card_id"], [])]]
            if affected:
                measure_centering(self.library, affected, remaining)
            write_catalogue(self.library, columns, remaining)
            images_root = (self.library / "images").resolve()
            originals_root = (self.library / capture.ORIGINALS_DIR).resolve()
            for side in ("front_file", "back_file"):
                rel = row.get(side) or ""
                if not rel:
                    continue
                path = (self.library / rel).resolve()
                if path.is_relative_to(images_root) and path.is_file():
                    path.unlink(missing_ok=True)
                try:
                    orig = (self.library / capture.ORIGINALS_DIR / Path(rel).relative_to("images")).resolve()
                except ValueError:
                    orig = None
                if orig is not None and orig.is_relative_to(originals_root) and orig.is_file():
                    orig.unlink(missing_ok=True)
            with self._thumbnails_lock:
                self._thumbnails.clear()
        return {"deleted": card_id}

    # ---- jobs

    def start(self, name: str, work, writes_catalogue: bool = True, upload_id: str = "",
              lane: str = WORK_LANE, kind: str = "tool", automatic: bool = False) -> dict:
        """Run ``work(job)`` in the background, in a lane. It returns the message that is shown when it is done.

        One job runs in a lane at a time: a scan does not wait for the cards of the last one to be
        read, and the other way round.
        """
        with self.lock:
            running = self.running(lane)
            if running is not None:
                raise ApiError(f"'{running.name}' is still running", HTTPStatus.CONFLICT)
            job = self.jobs[lane] = Job(name, writes_catalogue, upload_id, lane, kind, automatic)

        def run() -> None:
            try:
                job.ended("done", work(job) or "Done")
            except (capture.CaptureError, identify.IdentifyError, prices.PriceError, pricedb.PriceDbError,
                    backup.BackupError, sets.SetError, grader.GraderError, ApiError) as error:
                job.ended("failed", str(error))
            except Exception as error:   # shown in the app instead of ending the thread silently
                job.say(traceback.format_exc())
                job.ended("failed", f"{type(error).__name__}: {error}")
            if lane == WORK_LANE:
                self._wake.set()   # the lane is free: cards that came in meanwhile are worked through now

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    def cancel(self, lane: str = "") -> dict:
        """Stop the job that is running in a lane; without one, whatever is running (a scan before the rest)."""
        if lane and lane not in LANES:
            raise ApiError("lane: scan or work")
        job = self.running(lane) if lane else (self.running(SCAN_LANE) or self.running(WORK_LANE))
        if not job or job.state != "running" or not (job.process is not None or job.stoppable):
            raise ApiError("Nothing is running that can be stopped")
        job.cancelled = True
        job.stop.set()
        if job.process is not None:
            job.process.terminate()
        return job.as_dict()

    def _added(self, rows: list[dict], second_look: bool = False) -> str:
        """Say what was added, and have the new cards measured, read and priced behind the scenes.

        That is no part of the scan: the scanner is free for the next stack as soon as the cards
        of this one are in the library (see ``_work_through``).

        ``second_look`` says that the cards are in the library already and went through once more,
        the other way round: they are joined to their first scans once they are read (see
        ``_join_second_looks``).
        """
        if not rows:
            raise ApiError("No cards were scanned")
        batch = rows[0]["batch"]   # as the library spells it, which may not be how it was typed
        if second_look:
            added = {row["card_id"] for row in rows}
            with self.lock:
                columns, catalogue = read_catalogue(self.library)
                for row in catalogue:
                    if row["card_id"] in added:
                        row[duplicates.SECOND_LOOK_COLUMN] = duplicates.SECOND_LOOK_WAITING
                write_catalogue(self.library, columns, catalogue)
        to_review = sum(row["status"] == capture.STATUS_REVIEW for row in rows)
        look_alikes = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
        cut_off = sum(capture.is_cut_off(row) for row in rows)
        with self._pipeline_lock:
            self._new_cards |= {row["card_id"]: batch for row in rows}
        self._go_on()
        return (f"{cards_of(len(rows))} added to {batch}"
                + (f"; {to_review} to look at" if to_review else "")
                + (f"; the scans of {cut_off} begin at the card's leading edge or after it" if cut_off else "")
                + (f"; {look_alikes} look like a card that is already in the library" if look_alikes else ""))

    # ---- the cards that wait: measured, read, priced and graded behind the scenes

    def watch(self) -> None:
        """Have the cards that wait worked through by themselves from here on (see ``_watch``)."""
        if self._watcher is None:
            if PIPELINE_START_SECONDS is not None:   # what was left waiting when the app was stopped
                self._try_again_in(PIPELINE_START_SECONDS)
            self._watcher = threading.Thread(target=self._watch, daemon=True)
            self._watcher.start()

    def close(self) -> None:
        """End what ``watch`` started."""
        self._closed.set()
        self._wake.set()

    def _watch(self) -> None:
        """Start a go at the cards that wait whenever there is reason to: see ``_go_on``."""
        while not self._closed.is_set():
            with self._pipeline_lock:
                pause = None if self._retry_at is None else max(0.0, self._retry_at - time.monotonic())
            self._wake.wait(pause)
            self._wake.clear()
            if self._closed.is_set():
                break
            try:
                self._go_on()
            except Exception:   # noqa: BLE001 - the next go is tried all the same
                traceback.print_exc()

    def asked_again(self, server: dict) -> dict:
        """What was found of a model server that someone had asked again; returns it.

        When it answers, the cards that wait for it are tried now: not when their pause is over.
        """
        with self._pipeline_lock:
            pending = self._retry_at is not None
        if server.get("reachable") and pending:
            self._retry_pause = PIPELINE_RETRY_SECONDS or 0.0
            self._try_again_in(0)
        return server

    def _try_again_in(self, seconds: float | None) -> None:
        """Have the cards that wait tried again by themselves in so many seconds; with None, not at all."""
        with self._pipeline_lock:
            self._retry_at = None if seconds is None else time.monotonic() + seconds
        self._wake.set()

    def _go_on(self) -> None:
        """Start working through the cards that wait, when there is reason to and the work lane is free.

        There is reason to when cards have come in, and when it is time to try the cards again
        that a model server left waiting (and that server answers now). While the lane is taken
        nothing is started: its job ends by looking here again.
        """
        with self._pipeline_lock:
            new = bool(self._new_cards)
            due = self._retry_at is not None and time.monotonic() >= self._retry_at
        if not (new or due) or self.running(WORK_LANE) is not None:
            return
        settings = self.settings()
        if not new:
            _, rows = read_catalogue(self.library)
            waiting = self.waiting(rows)
            if not settings["auto"] or not any(waiting.values()):
                self._try_again_in(None)
                return
            if not (waiting[STEP_MEASURE]
                    or (waiting[STEP_READ] and self.reader_state(refresh=True)["reachable"])
                    or (waiting[STEP_GRADE] and self.grader_state(refresh=True)["reachable"])):
                self._try_again_in(self._retry_pause)   # still gone: asked again later
                return
        try:
            self.start(PIPELINE_JOB if settings["auto"] else MEASURE_JOB, self._work_through,
                       writes_catalogue=False, kind="pipeline", automatic=True)
        except ApiError:   # the lane was taken meanwhile
            pass

    def _work_through(self, job: Job) -> str:
        """Work through the cards that wait, go after go, until no more have come in meanwhile.

        A go measures the cards that are not measured; and when the library is set to go on by
        itself it reads the unread ones, holds them against their sets, looks their prices up,
        names the new ones to set aside and has the AI grader grade them (see ``_go``). Cards
        that a model server left waiting are tried again later, by themselves.
        """
        job.stoppable = True
        said: list[str] = []
        while True:
            with self._pipeline_lock:
                new, self._new_cards = self._new_cards, {}
                self._retry_at = None
            _, rows = read_catalogue(self.library)
            waiting = self.waiting(rows)
            before = {step: len(cards) for step, cards in waiting.items()}
            auto = self.settings()["auto"]
            # The cards to set aside that are named are those of the stack that came in: that is the stack
            # in hand. A go that starts by itself, with no stack, names the cards that are only read now,
            # not the whole list again
            said = self._go(job, everything=auto,
                            new=new or {row["card_id"]: row["batch"] for row in waiting[STEP_READ]})
            if said:
                job.say("; ".join(said))
            with self._pipeline_lock:
                more = bool(self._new_cards)
            if job.stop.is_set() or not more:
                break
        job.at("")
        _, rows = read_catalogue(self.library)
        left = {step: len(cards) for step, cards in self.waiting(rows).items()}
        if job.stop.is_set():
            self._retry_pause = PIPELINE_RETRY_SECONDS or 0.0
        elif auto and PIPELINE_RETRY_SECONDS is not None and (left[STEP_READ] or left[STEP_GRADE]):
            # cards still wait for a model server: tried again by themselves, at longer and longer
            # pauses while nothing comes of it
            got_on = any(left[step] < before[step] for step in left)
            self._retry_pause = (PIPELINE_RETRY_SECONDS if got_on
                                 else min(PIPELINE_RETRY_MAX_SECONDS, max(self._retry_pause, 1.0) * 2))
            self._try_again_in(self._retry_pause)
        else:
            self._retry_pause = PIPELINE_RETRY_SECONDS or 0.0
        stopped = "Stopped: what was done is saved. " if job.stop.is_set() else ""
        return stopped + ("; ".join(said) or "Nothing to do")

    def _go(self, job: Job, new: dict[str, str] | None = None, everything: bool = True,
            batch: str | None = None, redo: bool = False) -> list[str]:
        """One go at the cards that wait. Returns what there is to say.

        ``new`` are the cards that are news, with the box of each: only they are named as cards
        to set aside (without it, every card that is to be set aside is named). Without
        ``everything`` the cards are measured and no more. ``batch`` keeps the go to one box, and
        ``redo`` reads cards again that were read before.
        """
        measured = self._measure_waiting(job, batch)
        said = []
        if everything and not job.stop.is_set():
            boxes = set((new or {}).values())
            said.append(self._process(job, batch, redo, new=None if new is None else set(new),
                                      new_batch=next(iter(boxes)) if len(boxes) == 1 else None))
            if not job.stop.is_set():
                said += self._grade_waiting(job, batch)
        said = [part for part in said if part]
        # (the measuring is said when it is all that was done: what a card reads and sells for says more)
        return said or ([f"{cards_of(measured)} measured"] if measured else [])

    def _measure_waiting(self, job: Job, batch: str | None = None) -> int:
        """Measure the centring and condition of the cards that have not been measured. Returns how many.

        The measuring takes a while and is done on the catalogue as it was: what it finds is
        added to the catalogue as it is by then.
        """
        _, rows = read_catalogue(self.library)
        todo = [row for row in self.waiting(rows)[STEP_MEASURE] if batch is None or row["batch"] == batch]
        if not todo:
            return 0
        job.at(STEP_MEASURE, 0, len(todo))
        job.say(f"Measuring the centring and condition of {cards_of(len(todo))} ...")
        done_count = 0

        def on_progress(index: int, total: int) -> None:
            nonlocal done_count
            done_count = index
            job.at(STEP_MEASURE, index, total)

        measure_centering(self.library, todo, rows, stop=job.stop.is_set, on_progress=on_progress)
        processed = todo[:done_count]
        results = {row["card_id"]: {column: row.get(column, "") for column in MEASURE_COLUMNS} for row in processed}
        # a card whose images cannot be opened is not tried go after go
        self._gave_up[STEP_MEASURE] |= {row["card_id"] for row in processed if not row.get("corners_seen")}
        with self.lock:
            columns, rows = read_catalogue(self.library)
            for row in rows:
                row.update(results.get(row["card_id"], {}))
            write_catalogue(self.library, columns, rows)
        return len(processed)

    def _grade_cards(self, job: Job, todo: list[dict], url: str, give_way=lambda: False) -> tuple[int, list[str]]:
        """Have the AI grader grade cards, and save the grades as they come. Returns how many, and what failed.

        The grades are added to the catalogue as it is by then, a few cards at a time: a run that
        ends early keeps what it graded. A grader that fails card after card is not sent the rest.
        ``give_way`` is asked before every card whether to leave the rest for later.
        """
        total, graded, in_a_row = len(todo), 0, 0
        pending: dict[str, dict] = {}
        problems: list[str] = []

        def save() -> None:
            nonlocal pending
            if pending:
                with self.lock:
                    columns, rows = read_catalogue(self.library)
                    for row in rows:
                        if (result := pending.get(row["card_id"])) is not None:
                            grader.apply_grade_to_row(row, result)
                    write_catalogue(self.library, columns, rows)
                pending = {}

        job.at(STEP_GRADE, 0, total)
        try:
            for index, row in enumerate(todo, start=1):
                if job.stop.is_set() or give_way():
                    break
                front = self.library / row["front_file"]
                back = self.library / row["back_file"] if row.get("back_file") else None
                try:
                    pending[row["card_id"]] = grader.grade_card_images(
                        front, back if back is not None and back.is_file() else None, url=url)
                    graded, in_a_row = graded + 1, 0
                except grader.GraderError as error:
                    problems.append(f"{row['card_id']}: {error}")
                    in_a_row += 1
                    if not front.is_file():   # nothing to grade it on: it does not wait for the grader again
                        self._gave_up[STEP_GRADE].add(row["card_id"])
                job.at(STEP_GRADE, index, total)
                if len(pending) >= GRADE_SAVE_EVERY:
                    save()
                    job.say(f"AI graded {index} of {total} ...")
                if in_a_row >= GRADE_MAX_FAILED_IN_A_ROW:
                    problems.append(f"the AI grader failed {in_a_row} cards in a row: the rest are left for later")
                    break
        finally:
            save()
        return graded, problems

    def _grade_waiting(self, job: Job, batch: str | None = None) -> list[str]:
        """Have the AI grader grade the cards that it has not graded. Returns what there is to say.

        A grader that does not answer leaves the cards waiting for it, and that is no failure of
        the job: its grades are an extra, and the cards are graded once it answers again.

        The grading takes the longest and matters the least, so it gives way: the cards of the
        stack that was scanned last are graded first, and when another stack comes in meanwhile
        the rest is left until that stack has been measured, read and priced.
        """
        _, rows = read_catalogue(self.library)
        todo = [row for row in self.waiting(rows)[STEP_GRADE] if batch is None or row["batch"] == batch]
        if not todo:
            return []
        todo.sort(key=lambda row: row.get("scanned_at") or "", reverse=True)
        state = self.grader_state(refresh=True)
        if not state["reachable"]:
            job.say(f"The AI grader does not answer ({state['detail']}): {cards_of(len(todo))} wait for it")
            return []
        job.say(f"AI grading {cards_of(len(todo))} ...")
        graded, problems = self._grade_cards(job, todo, state["url"], give_way=lambda: bool(self._new_cards))
        for problem in problems[-5:]:
            job.say(problem)
        if problems:
            self.grader_state(refresh=True)   # so that the page says how the grader stands now
        return [f"{graded} AI graded"] if graded else []

    def scan(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
        resolution = int(options.get("resolution") or capture.DEFAULT_RESOLUTION)
        if not 1 <= resolution <= capture.MAX_FEEDER_RESOLUTION:
            raise ApiError(f"resolution: from 1 to {capture.MAX_FEEDER_RESOLUTION} dpi")
        chosen_device = str(options.get("device") or "").strip() or None
        scan_area = None if options.get("full_area") else capture.DEFAULT_SCAN_AREA_MM
        sides = 1 if options.get("single_sided") else 2

        def work(job: Job) -> str:
            job.stoppable = True
            if chosen_device:
                device = chosen_device
            else:
                # Without the card scanner, scanimage would take whatever scanner it finds first (a printer
                # on the network, say): better to say that the card scanner is not there
                job.say("Looking for the card scanner ...")
                device = capture.find_scanner()
                if device is None:
                    raise ApiError("The card scanner was not found. Switch it on, check that it is connected by Wi-Fi "
                                   "or USB, and press Scan feeder again.")
            job.at("scan")
            job.say(f"Scanning the feeder at {resolution} dpi"
                    + (" (full area)" if scan_area is None else "") + " ...")
            rows = capture.scan_into_library(
                self.library, batch, resolution, device, flip=bool(options.get("flip")),
                single_sided=bool(options.get("single_sided")), scan_area_mm=scan_area,
                on_process=lambda proc: setattr(job, "process", proc),
                stop_event=job.stop,
                on_progress=lambda done, total, _: self._cropping(job, done, total),
                # how many cards have left the feeder so far (how many there are in it is not known)
                on_pages=lambda pages: job.at("scan", (pages + sides - 1) // sides))
            return self._added(rows, bool(options.get("second_look")))
        return self.start(f"Scan into {batch}", work, writes_catalogue=False, lane=SCAN_LANE, kind="scan")

    def import_folder(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
        folder = Path(str(options.get("folder") or "")).expanduser()
        if not str(options.get("folder") or "").strip() or not folder.is_dir():
            raise ApiError(f"Not a folder: {folder}")

        def work(job: Job) -> str:
            job.stoppable = True
            job.say(f"Importing the scans in {folder} ...")
            rows = capture.import_folder(
                folder, self.library, batch, bool(options.get("single_sided")),
                stop_event=job.stop,
                on_progress=lambda done, total, _: self._cropping(job, done, total))
            return self._added(rows, bool(options.get("second_look")))
        return self.start(f"Import into {batch}", work, writes_catalogue=False, lane=SCAN_LANE, kind="import")

    def _failed_scan_folder(self, name: str) -> Path:
        cleaned = str(name or "").strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in (".", ".."):
            raise ApiError("Invalid saved scan folder name")
        root = (self.library / capture.FAILED_SCANS_DIR).resolve()
        folder = (root / cleaned).resolve()
        if not folder.is_relative_to(root) or folder == root or not folder.is_dir():
            raise ApiError(f"Saved scan folder not found: {cleaned}", HTTPStatus.NOT_FOUND)
        return folder

    def _remove_failed_meta(self, folder_name: str) -> None:
        meta_path = self.library / capture.FAILED_META_FILE
        if not meta_path.is_file():
            return
        try:
            stored = json.loads(meta_path.read_text())
        except (OSError, ValueError):
            return
        if isinstance(stored, dict) and folder_name in stored:
            stored.pop(folder_name, None)
            try:
                if stored:
                    meta_path.write_text(json.dumps(stored, indent=2) + "\n")
                else:
                    meta_path.unlink(missing_ok=True)
            except OSError:
                pass

    def retry_failed_scan(self, options: dict) -> dict:
        folder = self._failed_scan_folder(options.get("name") or "")
        default_batch = re.sub(r"-\d{8}-\d{6}$", "", folder.name)
        batch = str(options.get("batch") or default_batch).strip()
        _check_batch(batch)

        def work(job: Job) -> str:
            job.stoppable = True
            job.say(f"Retrying saved scan {folder.name} into {batch} ...")
            rows = capture.import_folder(
                folder, self.library, batch, bool(options.get("single_sided")),
                stop_event=job.stop,
                on_progress=lambda done, total, _: self._cropping(job, done, total))
            summary = self._added(rows, bool(options.get("second_look")))
            shutil.rmtree(folder, ignore_errors=True)
            self._remove_failed_meta(folder.name)
            return summary
        return self.start(f"Retry {folder.name}", work, writes_catalogue=False, lane=SCAN_LANE, kind="import")

    def delete_failed_scan(self, options: dict) -> dict:
        folder = self._failed_scan_folder(options.get("name") or "")
        shutil.rmtree(folder)
        self._remove_failed_meta(folder.name)
        return {"deleted": folder.name}

    @staticmethod
    def _cropping(job: Job, done: int, total: int) -> None:
        """Note how far a scan is with cropping its pages to the cards."""
        job.at("crop", done, total)
        if done == total or done % 10 == 0:
            job.say(f"Cropping {done} of {total} ...")

    def _read(self, job: Job, batch: str | None, redo: bool) -> list[str]:
        """Have the cards read that have not been (with ``redo``, all of them). Returns what there is to say.

        The card reader is first asked whether it is there, which takes a moment: when it is not,
        nothing is read. That, and whatever else goes wrong while the cards are read, leaves the
        cards unread for the next time and is said in the job's ``problem``: a job that could not
        read its cards has not done what it was for, though the rest of it is done all the same.
        """
        _, rows = read_catalogue(self.library)
        scoped = [row for row in rows if batch is None or row["batch"] == batch]
        to_read = scoped if redo else [row for row in scoped if is_unread(row)]
        if not to_read:
            return []
        settings = self.settings()
        reader = self.reader_state(refresh=True)
        if not reader["reachable"]:
            job.say(f"The card reader does not answer: {reader['detail']}")
            job.went_wrong(f"{cards_of(len(to_read))} not read: the card reader does not answer ({reader['detail']})")
            return [f"{cards_of(len(to_read))} not read, as the card reader does not answer: "
                    "they are read once it does"]
        said = []
        stoppable, job.stoppable = job.stoppable, True
        job.at(STEP_READ, 0, len(to_read))
        job.say(f"Reading {cards_of(len(to_read))} ...")
        wanted = {row["card_id"] for row in to_read}
        try:
            # (the stack that just went through first: its cards to set aside are the ones waited for)
            read, _ = identify.identify_library(self.library, settings[READER_URL], settings[READER_MODEL], batch,
                                                redo=redo, say=job.say, stop=job.stop.is_set,
                                                progress=lambda done, total: job.at(STEP_READ, done, total),
                                                newest_first=True)
            said.append(f"{sum(bool(row['card_code']) for row in read)} of {len(to_read)} identified")
            left = self._unread(wanted)
            if left and not job.stop.is_set():
                said.append(f"{cards_of(left)} could not be read yet: they are read the next time")
                job.went_wrong(f"{cards_of(left)} could not be read")
        except identify.IdentifyError as error:
            # in full for whoever wants to know; in short: nothing is lost, the cards are read another time
            job.say(str(error))
            left = self._unread(wanted)
            said.append(f"{cards_of(left)} could not be read yet, as the card readers did not answer: "
                        "they are read the next time")
            job.went_wrong(f"{cards_of(left)} could not be read: the card readers did not answer")
            self.reader_state(refresh=True)   # so that the page says how the reader stands now
        except Exception as error:   # noqa: BLE001 - whatever it is: the cards are kept, and the rest goes on
            # (what was read before it went wrong is saved: see ``identify.identify_library``)
            job.say(traceback.format_exc())
            left = self._unread(wanted)
            what = f"{type(error).__name__}: {error}"
            said.append(f"{cards_of(left)} could not be read yet, as reading the cards stopped ({what}): "
                        "they are read the next time")
            job.went_wrong(f"{cards_of(left)} could not be read: reading the cards stopped with {what}")
        job.stoppable = stoppable
        return said

    def _process(self, job: Job, batch: str | None = None, redo: bool = False, new: set[str] | None = None,
                 new_batch: str | None = None) -> str:
        """Read the unread cards, hold them against their sets, look their prices up, and say which to set aside.

        ``batch`` keeps the reading and the list of cards to set aside to one box. ``new`` are the
        cards that were just added, to ``new_batch``: only they are named as cards to set aside.
        Cards that could not be read stay unread, and the rest is done all the same (see ``_read``).
        """
        said = self._read(job, batch, redo)
        said += self._check_and_price(job)
        said += self._join_second_looks(job)

        settings = self.settings()
        _, rows = read_catalogue(self.library)
        places = load_places(rows)
        aside = [row for row in rows
                 if (new is None or row["card_id"] in new)
                 and (batch is None or row["batch"] == batch)
                 and row.get(KEPT_APART_COLUMN) != "yes" and set_aside(row, settings)
                 and row.get(duplicates.DUPLICATE_COLUMN) != duplicates.RESCAN]   # a second scan is no further card
        if aside:
            cards = [f"card {places[row['card_id']][0]} of {places[row['card_id']][1]} "
                     f"{(row.get('player') or row['card_id']).title()} #{row.get('card_number') or '?'}"
                     for row in aside]
            # which ones is for the page's list and the notification: the message only says how many
            job.say("To set aside: " + ", ".join(cards))
            said.append(f"{len(aside)} to set aside")
            if settings["notify"]:
                box = new_batch or batch
                notify(f"{cards_of(len(aside))} to set aside" + (f" from {box}" if box else ""),
                       ", ".join(cards[:6]) + (f" and {len(cards) - 6} more" if len(cards) > 6 else ""))
        elif new:
            said.append("none to set aside")
        return "; ".join(said)

    def _unread(self, wanted: set[str]) -> int:
        """How many of some cards have not been read, as the catalogue is now."""
        _, rows = read_catalogue(self.library)
        return sum(1 for row in rows if row["card_id"] in wanted and is_unread(row))

    def _join_second_looks(self, job: Job) -> list[str]:
        """Join the cards of a second look to their first scans, and measure each card on both.

        Returns what there is to say.

        A card of a second look waits until it has been read: its code says which card of the
        library it is a scan of (see ``duplicates.join_second_looks``). It becomes a rescan of that
        card, so it is no further copy of it; a card that the library does not hold stays a card.
        """
        with self.lock:
            columns, rows = read_catalogue(self.library)
            waiting = [row for row in rows if row.get(duplicates.SECOND_LOOK_COLUMN) == duplicates.SECOND_LOOK_WAITING
                       and row.get("card_code")]
            if not waiting:
                return []
            job.say(f"Joining {cards_of(len(waiting))} of a second look to their first scans ...")
            joined = duplicates.join_second_looks(
                waiting, rows, lambda row, earlier: borders_apart(self.library, row, earlier))
            for row in waiting:
                earlier, sure = joined.get(row["card_id"], ("", True))
                row[duplicates.SECOND_LOOK_COLUMN] = "" if earlier else duplicates.SECOND_LOOK_NONE
                if earlier:
                    row[duplicates.SAME_AS_COLUMN], row[duplicates.DUPLICATE_COLUMN] = earlier, duplicates.RESCAN
                    if not sure:
                        row["note"] = "; ".join(filter(None, [row.get("note"), (
                            f"second look: the library has several copies of this card, and it is not sure that "
                            f"{earlier} is the one that this is a second scan of")]))
            write_catalogue(self.library, columns, rows)
            together = {row["card_id"] for row in waiting if row["card_id"] in joined} | {
                earlier for earlier, _ in joined.values()}
        # the measuring takes a while: what it finds is added to the catalogue as it is by then
        todo = [row for row in rows if row["card_id"] in together]
        measure_centering(self.library, todo, rows)
        results = {row["card_id"]: {column: row.get(column, "") for column in MEASURE_COLUMNS} for row in todo}
        with self.lock:
            columns, rows = read_catalogue(self.library)
            for row in rows:
                row.update(results.get(row["card_id"], {}))
            write_catalogue(self.library, columns, rows)
        unsure = sum(not sure for _, sure in joined.values())
        without = len(waiting) - len(joined)
        # a card that went in the same way round as before shows the same corners again, and no more
        same_way = [row for row in todo if row["card_id"] in joined and capture.is_cut_off(row)
                    and condition.NOTE_CUT_OFF in (row.get("condition_note") or "")]
        if same_way:
            places = load_places(rows)
            job.say("Went in the same way round as before: " + ", ".join(
                f"card {places[row['card_id']][0]} of {places[row['card_id']][1]} "
                f"{(row.get('player') or row['card_id']).title()}" for row in same_way))
        return [f"{len(joined)} of {cards_of(len(waiting))} of the second look joined to their first scans and "
                "measured on both"
                + (f" ({unsure} of them to one of several copies: check those)" if unsure else "")
                + (f"; {len(same_way)} went in the same way round as before and show no more than they did: turn "
                   "them round and scan them as a second look once more" if same_way else "")
                + (f"; {without} are not in the library yet and stay as new cards" if without else "")]

    def _check_and_price(self, job: Job) -> list[str]:
        """Hold the cards against the lists of their sets and look their prices up. Returns what there is to say."""
        said = []
        changed = self._check_sets()
        if changed:
            said.append(f"{changed} checked against the list of their set")
        job.at(STEP_PRICE)
        job.say("Looking the prices up ...")
        looked_up, found = prices.price_library(self.library, say=self._price_remarks(job))
        if looked_up:
            said.append(f"prices found for {found} of {looked_up}")
        return said

    @staticmethod
    def _price_remarks(job: Job):
        """What the price look-up says that matters here: not every card's prices, but the sets without any."""
        return lambda line: job.say(line) if line.startswith("The price guide") else None

    def process(self, options: dict) -> dict:
        """Everything that follows a scan, for the cards that are in the library already: of one box, or of all.

        This is the go that a scan starts by itself (see ``_go``), started by hand: also when the
        library is set not to go on by itself, and for cards that a step gave up on.
        """
        batch = str(options.get("batch") or "").strip() or None
        redo = bool(options.get("redo"))

        def work(job: Job) -> str:
            job.stoppable = True
            for gave_up in self._gave_up.values():
                gave_up.clear()
            with self._pipeline_lock:   # the cards that came in are taken along by this go
                new, self._new_cards = self._new_cards, {}
            said = "; ".join(self._go(job, new=new or None, batch=batch, redo=redo))
            job.at("")
            stopped = "Stopped: what was done is saved. " if job.stop.is_set() else ""
            return stopped + (said or "Nothing to do")
        name = f"{PIPELINE_JOB} ({batch})" if batch else PIPELINE_JOB
        return self.start(name, work, writes_catalogue=False, kind="pipeline")

    def change_settings(self, options: dict) -> dict:
        with self.lock:
            before = self.settings()
            settings = save_settings(self.library, options, self.url, self.grader_url)
        # set to go on by itself, or given another model server: the cards that wait are tried now
        if settings["auto"] and any(settings[name] != before[name] for name in ("auto", READER_URL, READER_MODEL,
                                                                               GRADER_URL)):
            self._retry_pause = PIPELINE_RETRY_SECONDS or 0.0
            if PIPELINE_RETRY_SECONDS is not None:
                self._try_again_in(0)
        return settings

    def identify(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip() or None
        redo = bool(options.get("redo"))

        def work(job: Job) -> str:
            settings = self.settings()
            _, before = read_catalogue(self.library)
            wanted = {row["card_id"] for row in before if (batch is None or row["batch"] == batch) and (
                is_unread(row) or (redo and row.get(identify.READ_BY_COLUMN) != identify.BY_HAND))}
            if wanted:
                # asked first: a reader that is gone is found out in a moment, not by a timeout for every card
                reader = self.reader_state(refresh=True)
                if not reader["reachable"]:
                    raise identify.IdentifyError(f"The card reader does not answer ({reader['detail']}): "
                                                 f"{cards_of(len(wanted))} not read")
            job.stoppable = True
            job.at(STEP_READ, 0, len(wanted))
            job.say("Reading the cards ...")
            try:
                rows, _ = identify.identify_library(self.library, settings[READER_URL], settings[READER_MODEL], batch,
                                                    redo, say=job.say, stop=job.stop.is_set,
                                                    progress=lambda done, total: job.at(STEP_READ, done, total))
            except identify.IdentifyError:
                self.reader_state(refresh=True)   # so that the page says how the reader stands now
                raise
            job.at("")
            stopped = "Stopped: the cards that were read are saved. " if job.stop.is_set() else ""
            left = self._unread(wanted)
            if left and not stopped:
                job.went_wrong(f"{cards_of(left)} could not be read")
            # what was read is held against the lists of the sets, which puts a name right that was read a letter off
            self._check_sets()
            _, catalogue = read_catalogue(self.library)
            read = {row["card_id"] for row in rows}
            rows = [row for row in catalogue if row["card_id"] in read]
            alerts = sum(bool(row.get(identify.ALERT_COLUMN)) for row in catalogue
                         if batch is None or row["batch"] == batch)
            if not rows:
                return f"{stopped or 'No cards left to identify; '}{alerts} on the watchlist"
            coded = sum(bool(row["card_code"]) for row in rows)
            return (f"{stopped}{coded} of {len(rows)} identified, {len(rows) - coded} to look at; "
                    f"{alerts} on the watchlist")
        name = f"Identify ({batch})" if batch else "Identify"
        # the cards can be worked on meanwhile: what is read is added to the catalogue as it stands then
        return self.start(name, work, writes_catalogue=False)

    def assess(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip() or None
        redo = bool(options.get("redo"))

        def work(job: Job) -> str:
            job.stoppable = True
            with self.lock:   # first of all: the rest is worked out from the fronts
                columns, rows = read_catalogue(self.library)
                scoped = [row for row in rows if batch is None or row["batch"] == batch]
                unchecked = sum(not row.get(capture.SIDES_COLUMN) for row in scoped)
                if unchecked:
                    job.say(f"Checking which side of {cards_of(unchecked)} is the front ...")
                    try:
                        swapped = fix_sides(self.library, scoped)
                    finally:   # also when it fails halfway: images have changed places by then
                        write_catalogue(self.library, columns, rows)
                else:
                    swapped = 0
            fronts = [row for row in scoped if row.get("front_file") and (self.library / row["front_file"]).is_file()]
            # with ``redo`` every card: one whose front is gone loses what was measured on it
            todo = scoped if redo else [row for row in fronts if not row.get("centering_worst") or is_stale(row)]
            job.say(f"Measuring the centring and condition of {cards_of(len(todo))} ...")
            done_count = 0

            def on_progress(index: int, total: int) -> None:
                nonlocal done_count
                done_count = index
                job.at(STEP_MEASURE, index, total)
                if index == total or index % 25 == 0:
                    job.say(f"Measured {index} of {total} ...")

            measured = measure_centering(self.library, todo, rows, stop=job.stop.is_set, on_progress=on_progress)
            job.at("")
            processed = todo[:done_count]
            results = {row["card_id"]: {column: row[column] for column in MEASURE_COLUMNS} for row in processed}
            stopped = "Stopped: " if job.stop.is_set() else ""
            message = f"{stopped}Centring measured on {measured} of {cards_of(len(processed))}"
            if swapped:
                message = (f"{cards_of(swapped)} had the back as the front and were put right; "
                           + message[0].lower() + message[1:])
            with self.lock:   # read again: measuring took a while
                columns, rows = read_catalogue(self.library)
                for row in rows:
                    row.update(results.get(row["card_id"], {}))
                same_before = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
                duplicates.mark_look_alikes(self.library, rows)
                duplicates.mark_same_codes(rows)
                write_catalogue(self.library, columns, rows)
            same = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
            if same != same_before:
                message += f"; {same} the same as an earlier card"
            return message
        name = f"Assess ({batch})" if batch else "Assess"
        return self.start(name, work, writes_catalogue=False)

    def ai_grade_batch(self, options: dict) -> dict:
        """Have the AI grader grade the cards of one box, or of all: those without a grade, or all with ``redo``."""
        batch = str(options.get("batch") or "").strip() or None
        redo = bool(options.get("redo"))

        def work(job: Job) -> str:
            job.stoppable = True
            state = self.grader_state(refresh=True)
            if not state["reachable"]:
                raise grader.GraderError(f"The AI grader does not answer ({state['detail']})")
            _, rows = read_catalogue(self.library)
            scoped = [row for row in rows
                      if (batch is None or row["batch"] == batch)
                      and row.get(duplicates.DUPLICATE_COLUMN) != duplicates.RESCAN
                      and row.get("front_file") and (self.library / row["front_file"]).is_file()]
            todo = scoped if redo else [row for row in scoped if not (row.get("ai_grade") and row.get("ai_probs"))]
            if not todo:
                return "Every scanned card has an AI grade already"
            job.say(f"AI grading {cards_of(len(todo))} ...")
            graded, problems = self._grade_cards(job, todo, state["url"])
            job.at("")
            for problem in problems[-5:]:
                job.say(problem)
            if problems:
                job.went_wrong(f"{cards_of(len(todo) - graded)} could not be graded ({problems[-1]})"
                               if not job.stop.is_set() else "")
                self.grader_state(refresh=True)
            stopped = "Stopped: the grades so far are saved. " if job.stop.is_set() else ""
            return f"{stopped}{graded} of {cards_of(len(todo))} AI graded"

        name = f"AI grade ({batch})" if batch else "AI grade"
        return self.start(name, work, writes_catalogue=False)

    def prices(self, options: dict) -> dict:
        def work(job: Job) -> str:
            # first the lists of the sets: a card that was misread gets no prices
            self._check_sets()
            job.say("Looking the prices up ...")
            looked_up, found = prices.price_library(self.library, redo=bool(options.get("redo")),
                                                    say=self._price_remarks(job))
            if not looked_up:
                return "No identified cards to look up: identify the cards first"
            return f"Prices found for {found} of {looked_up} different cards"
        return self.start("Prices", work)

    def import_prices_csv(self, options: dict) -> dict:
        source = str(options.get("source") or "").strip()
        if not source:
            raise ApiError("Give a SportsCardsPro / PriceCharting CSV file path or download URL")
        year = str(options.get("year") or "").strip() or None
        brand = str(options.get("brand") or "").strip() or None
        label = str(options.get("label") or "").strip()
        sport = str(options.get("sport") or "baseball").strip()

        def work(job: Job) -> str:
            job.say(f"Importing prices from {pricedb.redact_url(source)} ...")
            imported = pricedb.import_pricecharting_csv(
                self.library, source, year=year, brand=brand, source_label=label, sport=sport, say=job.say)
            said = self._check_and_price(job)
            summary = (f"Imported {imported['sets']} set(s) ({imported['guide_rows']} priced lines, "
                       f"{imported['psa8_rows']} with PSA 8)")
            return "; ".join([summary, *said])
        return self.start("Import price CSV", work)

    def fetch_prices_api(self, options: dict) -> dict:
        token = str(options.get("token") or "").strip() or None
        batch = str(options.get("batch") or "").strip() or None
        only_missing = bool(options.get("only_missing", True))
        redo = bool(options.get("redo"))

        def work(job: Job) -> str:
            job.stoppable = True
            self._check_sets()
            job.say("Querying the PriceCharting / SportsCardsPro API ...")
            looked_up, found = pricedb.sync_from_api(
                self.library, token=token, batch=batch, only_missing=only_missing, redo=redo,
                say=job.say, stop=job.stop.is_set)
            stopped = "Stopped: fetched prices are saved. " if job.stop.is_set() else ""
            if not looked_up:
                return f"{stopped}No cards needed a PriceCharting API lookup"
            return f"{stopped}PriceCharting API matched {found} of {looked_up} distinct card(s)"
        name = f"PriceCharting API ({batch})" if batch else "PriceCharting API"
        return self.start(name, work, writes_catalogue=False)

    def decide_duplicates(self, options: dict) -> dict:
        """Say of several look-alikes at once that they are rescans, other copies, or undecided."""
        decision = clean_field(duplicates.DUPLICATE_COLUMN, options.get("duplicate"))
        wanted = options.get("card_ids")
        if not isinstance(wanted, list) or not wanted:
            raise ApiError("card_ids: the cards to decide")
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            changed = [row for row in rows if row["card_id"] in set(map(str, wanted))
                       and row.get(duplicates.SAME_AS_COLUMN)]
            # a rescan is measured together with the card that it is a scan of, and no longer when it is not one
            together = {row["card_id"] for row in changed} | {row[duplicates.SAME_AS_COLUMN] for row in changed}
            before = same_card(rows)
            for row in changed:
                row[duplicates.DUPLICATE_COLUMN] = decision
            after = same_card(rows)
            again = [row for row in rows if row["card_id"] in together
                     and [other["card_id"] for other in before.get(row["card_id"], [])]
                     != [other["card_id"] for other in after.get(row["card_id"], [])]]
            measure_centering(self.library, again, rows)
            write_catalogue(self.library, columns, rows)
        return {"changed": len(changed)}

    def set_kept_apart(self, options: dict) -> dict:
        """Mark several cards at once as kept apart from their box (or clear that mark)."""
        value = clean_field(KEPT_APART_COLUMN, options.get("kept_apart"))
        wanted = options.get("card_ids")
        if not isinstance(wanted, list) or not wanted:
            raise ApiError("card_ids: the cards to update")
        wanted_set = set(map(str, wanted))
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            changed = 0
            for row in rows:
                if row["card_id"] in wanted_set and (row.get(KEPT_APART_COLUMN) or "") != value:
                    row[KEPT_APART_COLUMN] = value
                    changed += 1
            if changed:
                write_catalogue(self.library, columns, rows)
        return {"changed": changed}

    def set_triage(self, options: dict) -> dict:
        """Update the triage status of several cards at once (or clear it)."""
        value = clean_field(TRIAGE_COLUMN, options.get("triage"))
        wanted = options.get("card_ids")
        if not isinstance(wanted, list) or not wanted:
            raise ApiError("card_ids: the cards to update")
        wanted_set = set(map(str, wanted))
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            changed = 0
            for row in rows:
                if row["card_id"] in wanted_set and (row.get(TRIAGE_COLUMN) or "") != value:
                    row[TRIAGE_COLUMN] = value
                    changed += 1
            if changed:
                write_catalogue(self.library, columns, rows)
        return {"changed": changed}

    def back_up(self, options: dict) -> dict:
        folder = str(options.get("folder") or "").strip()
        if not folder:
            raise ApiError("Give the folder that the backup goes into")

        def work(job: Job) -> str:
            job.say(f"Copying the library to {folder} ...")
            copied, total = backup.back_up(self.library, Path(folder))
            return f"Backup is up to date: {copied} of {total} file(s) copied to {folder}"
        return self.start("Backup", work, writes_catalogue=False)


def _check_batch(batch: str) -> None:
    try:
        capture.check_batch_name(batch)
    except capture.CaptureError as error:
        raise ApiError(str(error)) from error


def make_handler(app: CardApp, check_host: bool = True,
                 token: str | None = None) -> type[BaseHTTPRequestHandler]:
    """The request handler of an app. ``check_host`` refuses requests that were not addressed to this computer."""
    posts = {"/api/scan": app.scan, "/api/import": app.import_folder, "/api/upload": app.upload_cards,
             "/api/identify": app.identify, "/api/assess": app.assess, "/api/ai_grade": app.ai_grade_batch,
             "/api/cancel": lambda options: app.cancel(str(options.get("lane") or "")),
             "/api/prices": app.prices, "/api/prices/import": app.import_prices_csv,
             "/api/prices/api": app.fetch_prices_api, "/api/duplicates": app.decide_duplicates,
             "/api/kept_apart": app.set_kept_apart, "/api/triage": app.set_triage,
             "/api/failed_scans/retry": app.retry_failed_scan,
             "/api/failed_scans/delete": app.delete_failed_scan, "/api/backup": app.back_up,
             "/api/process": app.process, "/api/settings": app.change_settings}
    expected_token = (token or "").strip() or None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):   # noqa: A002 - the name is BaseHTTPRequestHandler's
            pass

        def _send(self, body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK,
                  headers: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: object, status: HTTPStatus = HTTPStatus.OK) -> None:
            self._send(json.dumps(data).encode(), "application/json", status)

        def _send_jpeg_etag(self, body: bytes, tag: str) -> None:
            if self.headers.get("If-None-Match") == tag:
                self.send_response(HTTPStatus.NOT_MODIFIED)
                self.end_headers()
            else:
                self._send(body, "image/jpeg", headers={"ETag": tag})

        def _allowed(self) -> bool:
            """Whether the request is the app's own: a page of another site must not be able to use it."""
            host = self.headers.get("Host", "").strip()
            if host.startswith("["):
                end = host.find("]")
                if end < 0:
                    return False
                name = host[1:end].lower()
            else:
                name = host.rsplit(":", 1)[0].lower()
            if check_host and name not in LOCAL_HOSTS:
                return False
            origin = self.headers.get("Origin")
            return origin is None or urllib.parse.urlsplit(origin).netloc.lower() == host.lower()

        def _authorized(self, url: urllib.parse.SplitResult) -> bool:
            if not expected_token:
                return True
            if url.path in ("/", "/api/ping"):
                return True
            header = self.headers.get("Authorization", "").strip()
            if header.lower().startswith("bearer "):
                candidate = header[7:].strip()
            else:
                candidate = urllib.parse.parse_qs(url.query).get("token", [""])[0].strip()
            return bool(candidate) and hmac.compare_digest(candidate, expected_token)

        def _handle(self, respond) -> None:
            try:
                if not self._allowed():
                    raise ApiError("Not allowed from here", HTTPStatus.FORBIDDEN)
                if not self._authorized(urllib.parse.urlsplit(self.path)):
                    raise ApiError("Authorization required", HTTPStatus.UNAUTHORIZED)
                respond()
            except ApiError as error:
                self._json({"error": str(error)}, error.status)
            except (ValueError, TypeError, KeyError) as error:
                self._json({"error": f"Bad request: {error}"}, HTTPStatus.BAD_REQUEST)
            except OSError as error:   # a file of the library that is missing or cannot be written
                self._json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_GET(self) -> None:   # noqa: N802 - the name is BaseHTTPRequestHandler's
            url = urllib.parse.urlsplit(self.path)

            def respond() -> None:
                if url.path == "/":
                    self._send(INDEX_FILE.read_bytes(), "text/html; charset=utf-8")
                elif url.path == "/api/ping":
                    self._json(app.ping(auth_required=expected_token is not None))
                elif url.path == "/api/state":
                    self._json(app.state())
                elif url.path == "/api/job":
                    self._json(app.job.as_dict() if app.job else None)
                elif url.path == "/api/jobs":
                    # the job of each lane, and how the cards that wait stand
                    self._json(app.jobs_view() | {"queue": app.queue_state()})
                elif url.path == "/api/guide":
                    # the set lists and prices for the phone to keep (see ``offline``)
                    self._send(app.guide()[0], "application/json")
                elif url.path == "/api/reader":
                    # with ?refresh=1 the card reader is asked now; without, this is what was found last
                    asked = urllib.parse.parse_qs(url.query).get("refresh", [""])[0].lower() not in (
                        "", "0", "false", "no")
                    self._json(app.asked_again(app.reader_state(refresh=True)) if asked else app.reader_state())
                elif url.path == "/api/grader":
                    asked = urllib.parse.parse_qs(url.query).get("refresh", [""])[0].lower() not in (
                        "", "0", "false", "no")
                    self._json(app.asked_again(app.grader_state(refresh=True)) if asked else app.grader_state())
                elif url.path == "/api/scanners":
                    self._json(app.list_scanners())
                elif url.path == "/api/failed_scans":
                    self._json(list_failed_scans(app.library))
                elif url.path == "/api/submission.csv":
                    self._send(
                        app.submission_csv(),
                        "text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="psa-submission.csv"'},
                    )
                elif (inspect_match := re.fullmatch(r"/api/card/([^/]+)/inspect", url.path)):
                    self._json(app.inspect_card(urllib.parse.unquote(inspect_match.group(1))))
                elif (corner_match := re.fullmatch(r"/image/corner/([^/]+)/([^/]+)/([^/]+)", url.path)):
                    body, tag = app.corner_image(
                        urllib.parse.unquote(corner_match.group(1)),
                        urllib.parse.unquote(corner_match.group(2)),
                        urllib.parse.unquote(corner_match.group(3)),
                    )
                    self._send_jpeg_etag(body, tag)
                elif url.path.startswith("/image/"):
                    width_text = urllib.parse.parse_qs(url.query).get("w", [""])[0]
                    width = None
                    if width_text:
                        parsed = int(width_text)
                        if parsed <= 0:
                            raise ApiError("w: a positive width")
                        width = min(parsed, 2000)
                    body, tag = app.image(urllib.parse.unquote(url.path[len("/image/"):]), width)
                    self._send_jpeg_etag(body, tag)
                else:
                    raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            self._handle(respond)

        def do_POST(self) -> None:   # noqa: N802
            def respond() -> None:
                path = urllib.parse.urlsplit(self.path).path
                limit = MAX_UPLOAD_BYTES if path == "/api/upload" else MAX_REQUEST_BYTES
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= limit:
                    raise ApiError("The request is too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ApiError("A JSON object is expected")
                card = re.fullmatch(r"/api/card/([^/]+)(/rotate|/swap|/measure|/ai_grade|/device_read|/delete)?", path)
                if card and card.group(2) == "/swap":
                    self._json(app.swap_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/measure":
                    self._json(app.measure_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/ai_grade":
                    self._json(app.ai_grade_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/device_read":
                    self._json(app.device_read_card(urllib.parse.unquote(card.group(1)), body))
                elif card and card.group(2) == "/delete":
                    self._json(app.delete_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/rotate":
                    self._json(app.rotate_card(urllib.parse.unquote(card.group(1)), body.get("side"),
                                               int(body.get("degrees") or 0)))
                elif card:
                    self._json(app.update_card(urllib.parse.unquote(card.group(1)), body))
                elif path in posts:
                    self._json(posts[path](body))
                else:
                    raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            self._handle(respond)

        def do_DELETE(self) -> None:   # noqa: N802
            def respond() -> None:
                path = urllib.parse.urlsplit(self.path).path
                card = re.fullmatch(r"/api/card/([^/]+)", path)
                if card:
                    self._json(app.delete_card(urllib.parse.unquote(card.group(1))))
                else:
                    raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            self._handle(respond)

    return Handler


def make_server(library: Path, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                url: str = identify.DEFAULT_URL, token: str | None = None,
                grader_url: str = grader.DEFAULT_GRADER_URL) -> ThreadingHTTPServer:
    library.mkdir(parents=True, exist_ok=True)
    card_app = CardApp(library, url, grader_url=grader_url)

    class Server(ThreadingHTTPServer):
        def server_close(self) -> None:
            card_app.close()
            super().server_close()

    server = Server((host, port), make_handler(card_app, check_host=host in LOCAL_HOSTS, token=token))
    server.daemon_threads = True
    server.card_app = card_app
    card_app.watch()
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="A local web app to scan, identify, assess and label a card library")
    parser.add_argument("-l", "--library", type=Path, required=True,
                        help="Folder of the card library (created when it does not exist)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port to listen on (default: %(default)s)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address to listen on (default: %(default)s, this computer only). Only open to a "
                             "network that you trust")
    parser.add_argument("--lan", action="store_true",
                        help="Listen on all interfaces (0.0.0.0) so the iOS app can connect over local Wi-Fi")
    parser.add_argument("--token", default=os.environ.get(APP_TOKEN_ENV),
                        help=f"Optional bearer token to protect API access (or set {APP_TOKEN_ENV})")
    parser.add_argument("--url", default=identify.DEFAULT_URL,
                        help="Address of the model server that reads the cards, for a library whose settings name "
                             "none (Tools sets it); several, separated by commas, share the work "
                             "(default: %(default)s)")
    parser.add_argument("--grader-url", default=grader.DEFAULT_GRADER_URL,
                        help="Address of the ConvNeXt-V2 PSA grader server (Tools sets it; default: %(default)s)")
    parser.add_argument("--no_browser", action="store_true", help="Do not open the app in the browser")
    args = parser.parse_args(argv)
    host = "0.0.0.0" if args.lan else args.host

    try:
        server = make_server(args.library, host, args.port, args.url, token=args.token, grader_url=args.grader_url)
    except OSError as error:
        raise SystemExit(f"Could not listen on {host}:{args.port} ({error}). Is the app already running? "
                         "Otherwise choose another --port.") from error
    address = f"http://{'localhost' if host in LOCAL_HOSTS else host}:{server.server_address[1]}"
    print(f"Card library {args.library} is open at {address} (Ctrl+C stops the app)", flush=True)
    if not args.no_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
