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
import sqlite3
import subprocess
import sys
import tempfile
import threading
import traceback
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageOps

from card_grading import (
    ai_inspect,
    assess,
    backup,
    capture,
    condition,
    duplicates,
    embeddings,
    identify,
    local_ai,
    pricedb,
    prices,
    rarity,
    scans,
    sets,
    vision_pro,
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
TRIAGE_VALUES = ("", "evaluate", "rescan_600", "submit", "pass")
CORNER_CROP_FRACTION = 0.22
SUBMISSION_COLUMNS = [
    "card_id", "batch", "year", "brand", "card_number", "player", "scan_grade",
    "centering_left_right", "centering_top_bottom", "price_ungraded",
    "judged_grade", "judged_price", "est_fee", "est_net_gain", "note",
]
APP_COLUMNS = ["own_grade", "value", "rarity", "category", KEPT_APART_COLUMN, TRIAGE_COLUMN, *assess.CENTERING_COLUMNS,
               *condition.CONDITION_COLUMNS, prices.SCAN_GRADE_COLUMN,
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
MAX_FIELD_LENGTH = 200

JOB_LOG_LINES = 200
# what the page sends is a few lines of JSON; image uploads from iOS/Mac may be larger
MAX_REQUEST_BYTES = 1_000_000
MAX_UPLOAD_BYTES = 50_000_000
MAX_UPLOAD_CARDS = 40
APP_TOKEN_ENV = "CARD_GRADING_APP_TOKEN"
THUMBNAIL_CACHE_SIZE = 1000
SURFACE_DIR = ".surface"
THUMBS_DIR = ".thumbs"
MIN_SWEEP_FRAMES = 2
MAX_SWEEP_FRAMES = 8
SMALL_LIBRARY_AUTO_INDEX_LIMIT = 200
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


def _first_url(raw: object) -> str:
    for part in str(raw or "").split(","):
        cleaned = part.strip()
        if cleaned:
            return cleaned
    return ""


def _parse_int_option(value: object, *, default: int, minimum: int, maximum: int, name: str) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ApiError(f"{name}: expected a whole number")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as error:
        raise ApiError(f"{name}: expected a whole number") from error
    if not minimum <= parsed <= maximum:
        raise ApiError(f"{name}: from {minimum} to {maximum}")
    return parsed


def _looks_like_raw_image(data: bytes) -> bool:
    if len(data) < 4:
        return False
    return (
        data.startswith(b"\xff\xd8\xff")
        or data.startswith(b"\x89PNG\r\n\x1a\n")
        or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        or data.startswith((b"II*\x00", b"MM\x00*", b"GIF87a", b"GIF89a", b"BM"))
    )


def _decode_raw_image_pil(raw: bytes, label: str = "image") -> Image.Image:
    if not raw:
        raise ApiError(f"{label}: image data is required")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            rgb = ImageOps.exif_transpose(img).convert("RGB")
            rgb.load()
            return rgb
    except (OSError, ValueError) as error:
        raise ApiError(f"{label}: unreadable image ({error})") from error


def _decode_base64_pil(encoded: object, label: str = "image") -> Image.Image:
    if not isinstance(encoded, str) or not encoded.strip():
        raise ApiError(f"{label}: image data is required")
    text = encoded.strip()
    if "," in text and text[:64].lower().startswith("data:"):
        text = text.split(",", 1)[1]
    compact = re.sub(r"\s+", "", text)
    if not compact:
        raise ApiError(f"{label}: image data is required")
    try:
        raw = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ApiError(f"{label}: invalid base64 image data") from error
    return _decode_raw_image_pil(raw, label)


def _surface_paths(library: Path, card_id: str) -> tuple[Path, Path]:
    safe_id = _safe_card_id(card_id)
    root = (library / SURFACE_DIR).resolve()
    relief = (root / f"{safe_id}_relief.jpg").resolve()
    sweep = (root / f"{safe_id}_sweep.json").resolve()
    if not relief.is_relative_to(root) or not sweep.is_relative_to(root):
        raise ApiError("Invalid card_id", HTTPStatus.BAD_REQUEST)
    return relief, sweep


def _has_surface_relief(library: Path, card_id: str) -> bool:
    try:
        relief, _ = _surface_paths(library, card_id)
    except ApiError:
        return False
    return relief.is_file()


def _read_surface_sweep(library: Path, card_id: str) -> dict | None:
    try:
        _, sweep_path = _surface_paths(library, card_id)
    except ApiError:
        return None
    if not sweep_path.is_file():
        return None
    try:
        parsed = json.loads(sweep_path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def read_catalogue(library: Path) -> tuple[list[str], list[dict]]:
    """The columns and rows of a library's catalogue; both empty when it has none yet."""
    return capture.read_catalogue(library / CATALOGUE_FILE)


def write_catalogue(library: Path, columns: list[str], rows: list[dict]) -> None:
    """Replace a library's catalogue, adding the app's columns to it."""
    columns = columns + [column for column in APP_COLUMNS if column not in columns]
    capture.write_catalogue(library / CATALOGUE_FILE, columns, rows)


def load_settings(library: Path) -> dict:
    """The settings of a library: what its ``settings.json`` says, and the defaults for the rest."""
    try:
        stored = json.loads((library / SETTINGS_FILE).read_text())
    except (OSError, ValueError):
        stored = {}
    if not isinstance(stored, dict):
        return dict(DEFAULT_SETTINGS)
    loaded = dict(DEFAULT_SETTINGS)
    for name, default in DEFAULT_SETTINGS.items():
        value = stored.get(name)
        if isinstance(default, bool):
            if isinstance(value, bool):
                loaded[name] = value
        elif not isinstance(value, bool) and isinstance(value, (int, float)) and 0 <= value < 1e9:
            loaded[name] = float(value)
    return loaded


def save_settings(library: Path, changes: dict) -> dict:
    """Change settings of a library. Returns all of them. Raises ApiError for a setting or value that is none."""
    settings = load_settings(library)
    for name, value in changes.items():
        default = DEFAULT_SETTINGS.get(name)
        if default is None:
            raise ApiError(f"No such setting: {name}")
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ApiError(f"{name}: true or false")
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e9:
            raise ApiError(f"{name}: an amount such as 25")
        settings[name] = type(default)(value)
    temporary = library / (SETTINGS_FILE + ".tmp")
    temporary.write_text(json.dumps(settings, indent=2) + "\n")
    temporary.replace(library / SETTINGS_FILE)
    return settings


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


def card_view(
    row: dict,
    settings: dict | None = None,
    places: dict | None = None,
    *,
    inspection: dict | None = None,
    has_surface_relief: bool | None = None,
    library: Path | None = None,
) -> dict:
    """A card as the page gets it: its row, and what follows from it.

    That is the grade that grading it is judged by and the higher grade that it may still reach
    (see ``prices.judged_grade`` and ``prices.long_shot``), why it is to be set aside (the
    reasons, with "; " between them), its place in its feeder load, and probabilistic EV / AI
    inspection summary fields.
    """
    # the fingerprints are only of use to the duplicate check
    view = {column: value for column, value in row.items() if column != duplicates.FINGERPRINT_COLUMN}
    effective_settings = settings or DEFAULT_SETTINGS
    judged, centring = prices.judged_grade(row), prices.centring_grade(row)
    view["judged_grade"], view["judged_price"] = (str(judged[0]), f"{judged[1]:.2f}") if judged else ("", "")
    view["centring_grade"] = "" if centring is None else str(centring)
    # the highest grade that nothing seen on the scans rules out: by the centring, the corners and the border
    scanned = prices.scan_grade(row)
    view["scan_grade"] = "" if scanned is None else str(scanned)
    shot = prices.long_shot(row)
    view["long_grade"], view["long_price"] = (str(shot[0]), f"{shot[1]:.2f}") if shot else ("", "")
    view["set_aside"] = "; ".join(set_aside(row, effective_settings))
    view["load_place"], view["load_size"] = (places or {}).get(row.get("card_id"), ("", ""))
    profile = rarity.opportunity_profile(row, effective_settings)
    view["opportunity_score"] = profile["opportunity_score"]
    view["opportunity_reason"] = profile["opportunity_reason"]
    view["scarcity_tags"] = rarity.scarcity_tags(row)
    view["variation_hint"] = rarity.variation_hint(row)
    view["upside_grade"] = profile["upside_grade"]
    view["upside_price"] = profile["upside_price"]
    view.setdefault(TRIAGE_COLUMN, "")
    view.update(ai_inspect.summary_fields(inspection, view, grading_fee=effective_settings["fee"]))
    if has_surface_relief is None:
        cid = str(row.get("card_id") or "")
        has_surface_relief = _has_surface_relief(library, cid) if (library is not None and cid) else False
    view["has_surface_relief"] = bool(has_surface_relief)
    return view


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
            raise ApiError("triage: evaluate, rescan_600, submit, pass or nothing")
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


def _front_centring(front: Image.Image, cut_off: bool) -> Centering | None:
    return measure_centering_of(front, scan_start(front) if cut_off else "", universal=not cut_off)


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
                              *MEASURE_COLUMNS], ""))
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


class Job:
    """A step that runs in the background, one at a time."""

    _numbers = itertools.count(1)

    def __init__(self, name: str, writes_catalogue: bool):
        self.number = next(self._numbers)
        self.name = name
        self.writes_catalogue = writes_catalogue
        self.state = "running"
        self.message = ""
        self.log: list[str] = []
        self.process: subprocess.Popen | None = None
        self.cancelled = False
        # a job that looks at this now and then can be stopped; ``stoppable`` says that it does
        self.stop = threading.Event()
        self.stoppable = False

    def say(self, line: str) -> None:
        self.log.append(line)
        del self.log[:-JOB_LOG_LINES]

    def as_dict(self) -> dict:
        return {"number": self.number, "name": self.name, "state": self.state, "message": self.message,
                "log": self.log[-JOB_LOG_LINES:],
                "cancellable": (self.process is not None or self.stoppable) and self.state == "running"}


class CardApp:
    """The app's state: its library and the job that is running."""

    def __init__(self, library: Path, url: str = identify.DEFAULT_URL):
        self.library = library
        self.url = url   # the model server(s) that Identify asks unless the page names others
        self.job: Job | None = None
        self.lock = LibraryLock(library)
        self._thumbnails: dict[tuple, bytes] = {}
        self._thumbnails_lock = threading.Lock()
        self._heatmap_lock = threading.Lock()
        self._heatmap_tags: dict[str, str] = {}

    def _cached_inspections(self) -> dict[str, dict]:
        try:
            return ai_inspect.InspectionStore(self.library).get_all()
        except sqlite3.Error:
            return {}

    def _cached_inspection(self, card_id: str) -> dict | None:
        try:
            return ai_inspect.InspectionStore(self.library).get(card_id)
        except sqlite3.Error:
            return None

    # ---- what the app shows

    def state(self) -> dict:
        _, rows = read_catalogue(self.library)
        settings, places = load_settings(self.library), load_places(rows)
        inspections = self._cached_inspections()
        surface_dir = self.library / SURFACE_DIR
        relief_ids: set[str] = set()
        if surface_dir.is_dir():
            try:
                for entry in surface_dir.iterdir():
                    if entry.is_file() and entry.name.endswith("_relief.jpg"):
                        relief_ids.add(entry.name[:-len("_relief.jpg")])
            except OSError:
                relief_ids = set()
        try:
            held = sets.inventory(rows, sets.load_checklist(self.library))
        except sets.SetError:
            held = []
        try:
            db_stats = pricedb.stats(self.library)
        except pricedb.PriceDbError:
            db_stats = {"sets": 0, "guide_rows": 0, "checklist_rows": 0, "psa8_rows": 0, "has_token": False,
                        "last_import": ""}
        default_url, default_model = self._default_identify_endpoint()
        return {
            "library": str(self.library.resolve()),
            "cards": [
                card_view(
                    row,
                    settings,
                    places,
                    inspection=inspections.get(row["card_id"]),
                    has_surface_relief=row["card_id"] in relief_ids,
                )
                for row in rows
            ],
            "settings": settings,
            # what the library holds of every set that it has cards of, and what is missing
            "sets": held,
            "price_db": db_stats,
            "job": self.job.as_dict() if self.job else None,
            "scanner": shutil.which("scanimage") is not None or capture.sane_client.find_libsane() is not None,
            "failed_scans": list_failed_scans(self.library),
            "defaults": {"resolution": capture.DEFAULT_RESOLUTION, "url": default_url,
                         "model": default_model},
        }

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
            "scanner": shutil.which("scanimage") is not None,
            "auth_required": auth_required,
        }

    def upload_cards(self, options: dict) -> dict:
        """Import base64-encoded front/back card images uploaded from iOS or Mac."""
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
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
                    on_progress=lambda done, total, _: job.say(f"Cropping {done} of {total} ..."))
            return self._added(rows, bool(options.get("second_look"))) + self._then_process(job, options, rows)
        return self.start(f"Upload into {batch}", work)

    def _require_idle_writer(self) -> None:
        if self.job and self.job.state == "running" and self.job.writes_catalogue:
            raise ApiError(f"Wait until '{self.job.name}' has finished: it is working on the catalogue",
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

    def _find_reference_card_path(self, rows: list[dict], row: dict, side: str) -> Path | None:
        """Find the cleanest other physical copy of the same ``card_code`` for reference comparison."""
        code = str(row.get("card_code") or "").strip()
        if not code:
            return None
        card_id = row.get("card_id")
        is_rescan = row.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN
        same_as = row.get(duplicates.SAME_AS_COLUMN) or ""
        images = (self.library / "images").resolve()
        candidates: list[tuple[tuple[int, int, float, str], Path]] = []
        for other in rows:
            other_id = other.get("card_id") or ""
            if not other_id or other_id == card_id:
                continue
            if str(other.get("card_code") or "").strip() != code:
                continue
            if other.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN:
                continue
            if is_rescan and other_id == same_as:
                continue
            rel = other.get(f"{side}_file") or ""
            if not rel:
                continue
            path = (self.library / rel).resolve()
            if not path.is_relative_to(images) or not path.is_file():
                continue
            cond_g = prices.condition_grade(other) or 0
            scan_g = prices.scan_grade(other) or 0
            try:
                wear = float(other.get("corner_wear")) if other.get("corner_wear") else 9.9
            except (TypeError, ValueError):
                wear = 9.9
            candidates.append(((cond_g, scan_g, -wear, other_id), path))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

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
                    "method": "classic",
                    "confidence": 1.0,
                }
            universal = vision_pro.measure_universal_centering(front)
            if universal is not None:
                return universal.to_inspect_dict()
        return {"measured": False, "width": width, "height": height}

    def heatmap_image(self, card_id: str, side: str) -> tuple[bytes, str]:
        """Render and cache a surface defect heatmap JPEG for ``card_id`` (``front`` or ``back``)."""
        safe_id = _safe_card_id(card_id)
        _, rows = read_catalogue(self.library)
        row, path = self._resolve_card_image(rows, safe_id, side)
        ref_path = self._find_reference_card_path(rows, row, side)
        src_mtime_ns = path.stat().st_mtime_ns
        ref_mtime_ns = ref_path.stat().st_mtime_ns if ref_path is not None else 0
        tag = f'"{src_mtime_ns}-{ref_mtime_ns}-heatmap-{side}"'

        thumbs_dir = (self.library / THUMBS_DIR).resolve()
        cache_path = (thumbs_dir / f"heatmap_{safe_id}_{side}.jpg").resolve()
        if not cache_path.is_relative_to(thumbs_dir):
            raise ApiError("Invalid card_id", HTTPStatus.BAD_REQUEST)

        cache_key = str(cache_path)
        with self._heatmap_lock:
            if cache_path.is_file():
                cache_mtime_ns = cache_path.stat().st_mtime_ns
                recorded_tag = self._heatmap_tags.get(cache_key)
                if (
                    cache_mtime_ns >= src_mtime_ns
                    and cache_mtime_ns >= ref_mtime_ns
                    and (recorded_tag is None or recorded_tag == tag)
                ):
                    self._heatmap_tags[cache_key] = tag
                    return cache_path.read_bytes(), tag

        with Image.open(path) as src_img:
            dpi = float(row.get("dpi") or 0) or scans.stated_dpi(src_img) or 300.0
            if ref_path is not None:
                with Image.open(ref_path) as ref_img:
                    analysis = vision_pro.detect_surface_anomalies(src_img, reference=ref_img, dpi=dpi)
            else:
                analysis = vision_pro.detect_surface_anomalies(src_img, dpi=dpi)
            jpeg_bytes = vision_pro.render_defect_heatmap(src_img, analysis=analysis)

        with self._heatmap_lock:
            thumbs_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = thumbs_dir / f"heatmap_{safe_id}_{side}.{threading.get_ident()}.tmp"
            tmp_path.write_bytes(jpeg_bytes)
            os.replace(tmp_path, cache_path)
            self._heatmap_tags[cache_key] = tag
        return jpeg_bytes, tag

    def surface_sweep_card(self, card_id: str, options: dict) -> dict:
        """Fuse 2–8 raking-light photos for ``card_id`` into a relief map and surface report."""
        safe_id = _safe_card_id(card_id)
        _, rows = read_catalogue(self.library)
        if not any(other["card_id"] == safe_id for other in rows):
            raise ApiError(f"No card {safe_id}", HTTPStatus.NOT_FOUND)
        frames_raw = options.get("frames")
        if not isinstance(frames_raw, list) or len(frames_raw) < MIN_SWEEP_FRAMES:
            raise ApiError(f"frames: provide between {MIN_SWEEP_FRAMES} and {MAX_SWEEP_FRAMES} images")
        if len(frames_raw) > MAX_SWEEP_FRAMES:
            raise ApiError(f"frames: at most {MAX_SWEEP_FRAMES} images per surface sweep")

        pil_frames = [_decode_base64_pil(frame, f"frame {idx}") for idx, frame in enumerate(frames_raw, start=1)]
        try:
            result = vision_pro.analyze_raking_light_sweep(pil_frames)
        except ValueError as error:
            raise ApiError(str(error)) from error
        finally:
            for frame_img in pil_frames:
                frame_img.close()

        relief_path, sweep_path = _surface_paths(self.library, safe_id)
        relief_path.parent.mkdir(parents=True, exist_ok=True)
        public_sweep = result.to_public_dict()

        tid = threading.get_ident()
        tmp_relief = relief_path.parent / f"{safe_id}_relief.{tid}.tmp"
        tmp_relief.write_bytes(result["relief_jpeg"])
        os.replace(tmp_relief, relief_path)

        tmp_sweep = sweep_path.parent / f"{safe_id}_sweep.{tid}.tmp"
        tmp_sweep.write_text(json.dumps(public_sweep, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_sweep, sweep_path)

        return {
            "ok": True,
            "card_id": safe_id,
            "sweep": public_sweep,
            "relief_url": f"/image/surface_relief/{safe_id}",
        }

    def surface_relief_image(self, card_id: str) -> tuple[bytes, str]:
        """Serve a card's saved photometric raking-light relief JPEG with ETag."""
        safe_id = _safe_card_id(card_id)
        relief_path, _ = _surface_paths(self.library, safe_id)
        if not relief_path.is_file():
            raise ApiError(f"No surface relief for {safe_id}", HTTPStatus.NOT_FOUND)
        tag = f'"{relief_path.stat().st_mtime_ns}-relief"'
        return relief_path.read_bytes(), tag

    def _default_identify_endpoint(self) -> tuple[str, str]:
        """Default ``(url, model)`` for card identification, preferring ``ai_config.json`` when present."""
        if (self.library / local_ai.AI_CONFIG_FILE).is_file():
            cfg = local_ai.read_ai_config(self.library)
            url = str(cfg.get("url") or "").strip() or self.url
            model = str(cfg.get("model") or "").strip() or identify.DEFAULT_MODEL
            return url, model
        return self.url, identify.DEFAULT_MODEL

    def _resolve_ai_endpoint(self, options: dict) -> tuple[str, str, str, str]:
        """Resolve ``(provider, url, model, api_key)`` from request -> ai_config -> --url -> env keys."""
        cfg = local_ai.read_ai_config(self.library)
        has_cfg_file = (self.library / local_ai.AI_CONFIG_FILE).is_file()

        req_provider = str(options.get("provider") or "").strip().lower()
        req_url = _first_url(options.get("url") or "")
        req_model = str(options.get("model") or "").strip()

        cfg_provider = str(cfg.get("provider") or "auto").strip().lower()
        cfg_url = _first_url(cfg.get("url") or "") if has_cfg_file else ""
        cfg_model = str(cfg.get("inspect_model") or cfg.get("model") or "").strip()
        cfg_key_env = str(cfg.get("api_key_env") or "").strip()
        server_url = _first_url(self.url)

        chosen_model = req_model or cfg_model

        if req_provider in ("offline", "offline_cv", "none"):
            return "openai_compat", "", "", ""

        effective_provider = req_provider or (cfg_provider if has_cfg_file else "auto")
        valid_local_compat = ("openai_compat", "mlx-vlm", "vllm", "ollama", "lmstudio", "custom")
        local_default_urls = {
            "mlx-vlm": "http://127.0.0.1:8080",
            "vllm": "http://127.0.0.1:8001",
            "ollama": "http://127.0.0.1:11434",
            "lmstudio": "http://127.0.0.1:1234",
        }
        if effective_provider not in ("auto", "openai", "anthropic", "gemini", *valid_local_compat):
            raise ApiError(f"Unsupported AI provider: {effective_provider}")

        def env_key(default_var: str) -> str:
            if cfg_key_env:
                custom_val = os.environ.get(cfg_key_env, "").strip()
                if custom_val:
                    return custom_val
            return os.environ.get(default_var, "").strip()

        if effective_provider == "anthropic":
            return "anthropic", req_url, chosen_model, env_key("ANTHROPIC_API_KEY")
        if effective_provider == "gemini":
            return "gemini", req_url, chosen_model, env_key("GEMINI_API_KEY")
        if effective_provider == "openai":
            return (
                "openai_compat",
                req_url or "https://api.openai.com",
                chosen_model or "gpt-4o-mini",
                env_key("OPENAI_API_KEY"),
            )
        if effective_provider in valid_local_compat:
            url = req_url or cfg_url or local_default_urls.get(effective_provider, "") or server_url
            key = os.environ.get(cfg_key_env, "").strip() if cfg_key_env else ""
            return "openai_compat", url, chosen_model, key

        # effective_provider == "auto"
        if req_url:
            key = os.environ.get(cfg_key_env, "").strip() if cfg_key_env else ""
            return "openai_compat", req_url, chosen_model, key

        probe_urls: list[str] = []
        if cfg_url:
            probe_urls.append(cfg_url)
        if self.url:
            probe_urls.extend(part.strip() for part in self.url.split(",") if part.strip())
        endpoints = local_ai.discover_ai_endpoints(probe_urls, timeout=0.35)
        reachable = [ep for ep in endpoints if ep.get("reachable")]
        if reachable:
            first = reachable[0]
            model = chosen_model or (first["models"][0] if first.get("models") else "")
            key = os.environ.get(cfg_key_env, "").strip() if cfg_key_env else ""
            return "openai_compat", first["url"], model, key

        if cfg_url and cfg_url != local_ai.DEFAULT_AI_CONFIG["url"]:
            key = os.environ.get(cfg_key_env, "").strip() if cfg_key_env else ""
            return "openai_compat", cfg_url, chosen_model, key
        if server_url and server_url != identify.DEFAULT_URL:
            return "openai_compat", server_url, chosen_model, ""

        openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if openai_key:
            return "openai_compat", "https://api.openai.com", chosen_model or "gpt-4o-mini", openai_key
        anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if anthropic_key:
            return "anthropic", "", chosen_model, anthropic_key
        gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if gemini_key:
            return "gemini", "", chosen_model, gemini_key

        return "openai_compat", "", chosen_model, ""

    def get_ai_inspect(self, card_id: str) -> dict:
        """Return cached AI inspection report, fresh EV breakdown, and saved surface sweep."""
        safe_id = _safe_card_id(card_id)
        _, rows = read_catalogue(self.library)
        row = next((other for other in rows if other["card_id"] == safe_id), None)
        if row is None:
            raise ApiError(f"No card {safe_id}", HTTPStatus.NOT_FOUND)
        fee = load_settings(self.library)["fee"]
        report = self._cached_inspection(safe_id)
        ev = ai_inspect.compute_grading_ev(row, grading_fee=fee, ai_report=report)
        return {
            "ok": True,
            "card_id": safe_id,
            "report": report,
            "ev": ev,
            "has_surface_relief": _has_surface_relief(self.library, safe_id),
            "surface_sweep": _read_surface_sweep(self.library, safe_id),
        }

    def ai_inspect_card(self, card_id: str, options: dict) -> dict:
        """Run AI deep inspection + surface anomaly detection for one card and persist the report."""
        safe_id = _safe_card_id(card_id)
        _, rows = read_catalogue(self.library)
        row = next((other for other in rows if other["card_id"] == safe_id), None)
        if row is None:
            raise ApiError(f"No card {safe_id}", HTTPStatus.NOT_FOUND)
        settings = load_settings(self.library)
        fee = settings["fee"]
        places = load_places(rows)
        force = bool(options.get("force", False))
        provider, url, model, api_key = self._resolve_ai_endpoint(options)

        relief_path, _ = _surface_paths(self.library, safe_id)
        has_relief = relief_path.is_file()
        extra_surface = [relief_path] if has_relief else None

        try:
            report = ai_inspect.deep_inspect_card(
                self.library,
                row,
                url=url,
                model=model,
                api_key=api_key,
                provider=provider,
                grading_fee=fee,
                force=force,
                extra_surface_images=extra_surface,
                offline_fallback=True,
                save=True,
            )
        except ai_inspect.AiInspectError as error:
            raise ApiError(str(error)) from error

        surface_dict: dict | None = None
        front_rel = row.get("front_file") or ""
        if front_rel:
            images = (self.library / "images").resolve()
            front_path = (self.library / front_rel).resolve()
            if front_path.is_relative_to(images) and front_path.is_file():
                ref_path = self._find_reference_card_path(rows, row, "front")
                with Image.open(front_path) as front_img:
                    dpi = float(row.get("dpi") or 0) or scans.stated_dpi(front_img) or 300.0
                    if ref_path is not None:
                        with Image.open(ref_path) as ref_img:
                            surface = vision_pro.detect_surface_anomalies(front_img, reference=ref_img, dpi=dpi)
                    else:
                        surface = vision_pro.detect_surface_anomalies(front_img, dpi=dpi)
                surface_dict = surface.to_dict()

        updated_card = card_view(row, settings, places, inspection=report, has_surface_relief=has_relief)
        return {
            "ok": True,
            "card_id": safe_id,
            "report": report,
            "surface": surface_dict,
            "card": updated_card,
        }

    def batch_ai_inspect(self, options: dict) -> dict:
        """Start a tracked background job inspecting top opportunity cards."""
        min_score = _parse_int_option(options.get("min_score"), default=35, minimum=0, maximum=100, name="min_score")
        limit = _parse_int_option(options.get("limit"), default=25, minimum=1, maximum=500, name="limit")
        force = bool(options.get("force", False))
        box = str(options.get("box") or options.get("batch") or "").strip() or None
        provider, url, model, api_key = self._resolve_ai_endpoint(options)

        def work(job: Job) -> str:
            job.stoppable = True
            _, rows = read_catalogue(self.library)
            scoped = [row for row in rows if box is None or row.get("batch") == box]
            fee = load_settings(self.library)["fee"]
            job.say(f"Running AI inspection on up to {cards_of(limit)} (min score {min_score}) ...")

            def on_progress(done: int, total: int, cid: str) -> None:
                job.say(f"Inspected {done} of {total}: {cid}")

            reports = ai_inspect.batch_inspect_opportunities(
                self.library,
                scoped,
                limit=limit,
                min_score=min_score,
                progress=on_progress,
                stop=job.stop.is_set,
                url=url,
                model=model,
                api_key=api_key,
                provider=provider,
                grading_fee=fee,
                force=force,
                offline_fallback=True,
            )
            stopped = "Stopped: " if job.stop.is_set() else ""
            if not reports:
                return f"{stopped}No cards needed AI inspection (min score {min_score})"
            vlm_count = sum(1 for item in reports if item.get("mode") == "vlm")
            cv_count = len(reports) - vlm_count
            mode_note = f"{vlm_count} VLM, {cv_count} offline CV" if vlm_count else "offline CV"
            return f"{stopped}AI inspected {cards_of(len(reports))} ({mode_note})"

        name = f"AI Inspect ({box})" if box else "AI Inspect"
        return self.start(name, work, writes_catalogue=False)

    def embeddings_stats(self) -> dict:
        """Read visual embedding index stats without creating the SQLite DB if absent."""
        db_path = self.library / embeddings.INDEX_FILE
        avail = embeddings.available_backends()
        if not db_path.is_file():
            return {
                "ok": True,
                "indexed": 0,
                "total_cards": 0,
                "backends": {},
                "dim": 0,
                "db_path": str(db_path),
                "db_size_bytes": 0,
                "available_backends": avail,
            }
        stats = embeddings.EmbeddingIndex(self.library).stats()
        return {
            "ok": True,
            "indexed": stats["total_cards"],
            **stats,
            "available_backends": avail,
        }

    def index_embeddings(self, options: dict) -> dict:
        """Index card visual embeddings inline (``sync=True``) or in a tracked background job."""
        force = bool(options.get("force", False))
        sync = bool(options.get("sync", False))
        cfg_backend = str(local_ai.read_ai_config(self.library).get("embedding_backend") or "auto")
        backend = str(options.get("backend") or cfg_backend).strip() or "auto"
        try:
            embeddings.resolve_backend(backend)
        except ValueError as error:
            raise ApiError(str(error)) from error

        if sync:
            _, rows = read_catalogue(self.library)
            idx = embeddings.EmbeddingIndex(self.library)
            try:
                result = idx.index_library(self.library, rows, backend=backend, force=force)
            except embeddings.EmbeddingError as error:
                raise ApiError(str(error)) from error
            stats = idx.stats()
            return {"ok": True, "result": result, "stats": {"indexed": stats["total_cards"], **stats}}

        def work(job: Job) -> str:
            _, rows = read_catalogue(self.library)
            job.say(f"Indexing visual embeddings for {cards_of(len(rows))} ({backend}) ...")
            idx = embeddings.EmbeddingIndex(self.library)

            def on_progress(done: int, total: int) -> None:
                if done == total or done % 25 == 0:
                    job.say(f"Embedded {done} of {total} ...")

            result = idx.index_library(self.library, rows, backend=backend, force=force, progress=on_progress)
            return (
                f"Indexed {cards_of(result['indexed'])} ({result['unchanged']} unchanged, "
                f"{result['skipped']} skipped) in {result['elapsed_ms']:.0f} ms [{result['backend']}]"
            )

        return self.start("Index visual embeddings", work, writes_catalogue=False)

    def similar_cards(self, card_id: str, top_k: int = 6) -> dict:
        """Find visually similar cards to ``card_id`` via the embedding index."""
        safe_id = _safe_card_id(card_id)
        k = _parse_int_option(top_k, default=6, minimum=1, maximum=100, name="top_k")
        _, rows = read_catalogue(self.library)
        rows_by_id = {row["card_id"]: row for row in rows}
        row = rows_by_id.get(safe_id)
        if row is None:
            raise ApiError(f"No card {safe_id}", HTTPStatus.NOT_FOUND)

        db_path = self.library / embeddings.INDEX_FILE
        idx: embeddings.EmbeddingIndex | None = None
        if db_path.is_file():
            idx = embeddings.EmbeddingIndex(self.library)
            if idx.stats()["total_cards"] == 0 and len(rows) <= SMALL_LIBRARY_AUTO_INDEX_LIMIT:
                backend = str(local_ai.read_ai_config(self.library).get("embedding_backend") or "auto")
                idx.index_library(self.library, rows, backend=backend)
        elif len(rows) <= SMALL_LIBRARY_AUTO_INDEX_LIMIT:
            idx = embeddings.EmbeddingIndex(self.library)
            backend = str(local_ai.read_ai_config(self.library).get("embedding_backend") or "auto")
            idx.index_library(self.library, rows, backend=backend)

        if idx is None:
            return {"ok": True, "card_id": safe_id, "matches": []}

        if idx.get(safe_id) is not None:
            matches = idx.search_by_card(safe_id, top_k=k, rows_by_id=rows_by_id)
        else:
            front_rel = row.get("front_file") or ""
            images = (self.library / "images").resolve()
            front_path = (self.library / front_rel).resolve() if front_rel else None
            if front_path is not None and front_path.is_relative_to(images) and front_path.is_file():
                try:
                    with Image.open(front_path) as front_img:
                        matches = idx.search_image(front_img, top_k=k, exclude_card_id=safe_id, rows_by_id=rows_by_id)
                except embeddings.EmbeddingError as error:
                    raise ApiError(str(error)) from error
            else:
                matches = []
        return {"ok": True, "card_id": safe_id, "matches": matches}

    def _search_embeddings_image(self, image: Image.Image, top_k: int) -> dict:
        k = _parse_int_option(top_k, default=8, minimum=1, maximum=100, name="top_k")
        db_path = self.library / embeddings.INDEX_FILE
        if not db_path.is_file():
            return {"ok": True, "matches": []}
        _, rows = read_catalogue(self.library)
        rows_by_id = {row["card_id"]: row for row in rows}
        idx = embeddings.EmbeddingIndex(self.library)
        try:
            matches = idx.search_image(image, top_k=k, rows_by_id=rows_by_id)
        except embeddings.EmbeddingError as error:
            raise ApiError(str(error)) from error
        return {"ok": True, "matches": matches}

    def search_embeddings(self, options: dict) -> dict:
        """Search visually similar cards from a base64-encoded query image."""
        top_k = _parse_int_option(options.get("top_k"), default=8, minimum=1, maximum=100, name="top_k")
        encoded = options.get("image_b64")
        if encoded is None:
            encoded = options.get("image")
        img = _decode_base64_pil(encoded, "image_b64")
        try:
            return self._search_embeddings_image(img, top_k=top_k)
        finally:
            img.close()

    def search_embeddings_bytes(self, raw_bytes: bytes, top_k: int = 8) -> dict:
        """Search visually similar cards from raw JPEG/PNG image bytes."""
        k = _parse_int_option(top_k, default=8, minimum=1, maximum=100, name="top_k")
        img = _decode_raw_image_pil(raw_bytes, "image")
        try:
            return self._search_embeddings_image(img, top_k=k)
        finally:
            img.close()

    def verify_duplicate(self, options: dict) -> dict:
        """Physically compare two card scans to distinguish rescans from separate copies."""
        _, rows = read_catalogue(self.library)
        rows_by_id = {row["card_id"]: row for row in rows}

        if "card_id_a" in options or "card_id_b" in options:
            card_id_a = _safe_card_id(options.get("card_id_a") or "")
            card_id_b = _safe_card_id(options.get("card_id_b") or "")
        elif "card_id" in options:
            card_id_a = _safe_card_id(options.get("card_id") or "")
            row_a = rows_by_id.get(card_id_a)
            if row_a is None:
                raise ApiError(f"No card {card_id_a}", HTTPStatus.NOT_FOUND)
            partner = str(row_a.get(duplicates.SAME_AS_COLUMN) or "").strip()
            if not partner:
                partner = next(
                    (
                        other["card_id"]
                        for other in rows
                        if str(other.get(duplicates.SAME_AS_COLUMN) or "").strip() == card_id_a
                    ),
                    "",
                )
            if not partner:
                raise ApiError(f"Card {card_id_a} has no same_as duplicate partner")
            card_id_b = _safe_card_id(partner)
        else:
            raise ApiError("Provide card_id_a and card_id_b, or card_id")

        _, path_a = self._resolve_card_image(rows, card_id_a, "front")
        _, path_b = self._resolve_card_image(rows, card_id_b, "front")
        with Image.open(path_a) as img_a, Image.open(path_b) as img_b:
            comparison = embeddings.compare_physical_cards(img_a, img_b)
        return {
            "ok": True,
            "card_id_a": card_id_a,
            "card_id_b": card_id_b,
            "comparison": comparison,
        }

    def ai_status(self) -> dict:
        """Unified local/cloud AI hardware, endpoint discovery, config, embeddings, and inspect count."""
        urls = [part.strip() for part in self.url.split(",") if part.strip()]
        report = local_ai.ai_status_report(self.library, configured_urls=urls)
        emb_stats = {key: value for key, value in self.embeddings_stats().items() if key != "ok"}
        inspected_count = len(self._cached_inspections())
        return {
            "ok": True,
            **report,
            "embeddings": emb_stats,
            "inspected_count": inspected_count,
        }

    def update_ai_config(self, options: dict) -> dict:
        """Persist library AI preferences safely (never storing raw secrets) and return refreshed status."""
        try:
            local_ai.write_ai_config(self.library, options)
        except local_ai.LocalAIError as error:
            raise ApiError(str(error)) from error
        return self.ai_status()

    def submission_csv(self) -> bytes:
        """Export all non-rescan cards triaged as ``submit`` as a PSA submission CSV."""
        _, rows = read_catalogue(self.library)
        fee = load_settings(self.library)["fee"]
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
            return card_view(
                row,
                load_settings(self.library),
                load_places(rows),
                inspection=self._cached_inspection(row["card_id"]),
                library=self.library,
            )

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
            return card_view(
                row,
                load_settings(self.library),
                load_places(rows),
                inspection=self._cached_inspection(row["card_id"]),
                library=self.library,
            )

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
            return card_view(
                row,
                load_settings(self.library),
                load_places(rows),
                inspection=self._cached_inspection(row["card_id"]),
                library=self.library,
            )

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
            return card_view(
                row,
                load_settings(self.library),
                load_places(rows),
                inspection=self._cached_inspection(row["card_id"]),
                library=self.library,
            )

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
            try:
                safe_id = _safe_card_id(card_id)
                thumbs_dir = (self.library / THUMBS_DIR).resolve()
                for side in ("front", "back"):
                    hm = (thumbs_dir / f"heatmap_{safe_id}_{side}.jpg").resolve()
                    if hm.is_relative_to(thumbs_dir):
                        hm.unlink(missing_ok=True)
                relief_path, sweep_path = _surface_paths(self.library, safe_id)
                relief_path.unlink(missing_ok=True)
                sweep_path.unlink(missing_ok=True)
            except ApiError:
                pass
            try:
                ai_inspect.InspectionStore(self.library).delete(card_id)
            except sqlite3.Error:
                pass
            if (self.library / embeddings.INDEX_FILE).is_file():
                try:
                    embeddings.EmbeddingIndex(self.library).delete(card_id)
                except sqlite3.Error:
                    pass
            with self._thumbnails_lock:
                self._thumbnails.clear()
            with self._heatmap_lock:
                self._heatmap_tags.clear()
        return {"deleted": card_id}

    # ---- jobs

    def start(self, name: str, work, writes_catalogue: bool = True) -> dict:
        """Run ``work(job)`` in the background. It returns the message that is shown when it is done."""
        with self.lock:
            if self.job and self.job.state == "running":
                raise ApiError(f"'{self.job.name}' is still running", HTTPStatus.CONFLICT)
            job = self.job = Job(name, writes_catalogue)

        def run() -> None:
            try:
                job.message = work(job) or "Done"
                job.state = "done"
            except (capture.CaptureError, identify.IdentifyError, prices.PriceError, pricedb.PriceDbError,
                    backup.BackupError, sets.SetError, ai_inspect.AiInspectError, embeddings.EmbeddingError,
                    local_ai.LocalAIError, ApiError) as error:
                job.message, job.state = str(error), "failed"
            except Exception as error:   # shown in the app instead of ending the thread silently
                job.say(traceback.format_exc())
                job.message, job.state = f"{type(error).__name__}: {error}", "failed"

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    def cancel(self) -> dict:
        job = self.job
        if not job or job.state != "running" or not (job.process is not None or job.stoppable):
            raise ApiError("Nothing is running that can be stopped")
        job.cancelled = True
        job.stop.set()
        if job.process is not None:
            job.process.terminate()
        return job.as_dict()

    def _added(self, rows: list[dict], second_look: bool = False) -> str:
        """Measure the centring of cards that were just added, and say what was added.

        ``second_look`` says that the cards are in the library already and went through once more,
        the other way round: they are joined to their first scans once they are read (see
        ``_join_second_looks``).
        """
        if not rows:
            raise ApiError("No cards were scanned")
        added = {row["card_id"] for row in rows}
        batch = rows[0]["batch"]   # as the library spells it, which may not be how it was typed
        with self.lock:
            columns, catalogue = read_catalogue(self.library)
            new = [row for row in catalogue if row["card_id"] in added]
            measure_centering(self.library, new, catalogue)
            if second_look:
                for row in new:
                    row[duplicates.SECOND_LOOK_COLUMN] = duplicates.SECOND_LOOK_WAITING
            write_catalogue(self.library, columns, catalogue)
        to_review = sum(row["status"] == capture.STATUS_REVIEW for row in rows)
        look_alikes = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
        cut_off = sum(capture.is_cut_off(row) for row in rows)
        return (f"{cards_of(len(rows))} added to {batch}"
                + (f"; {to_review} to look at" if to_review else "")
                + (f"; the scans of {cut_off} begin at the card's leading edge or after it" if cut_off else "")
                + (f"; {look_alikes} look like a card that is already in the library" if look_alikes else ""))

    def scan(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
        resolution = int(options.get("resolution") or capture.DEFAULT_RESOLUTION)
        if not 1 <= resolution <= capture.MAX_FEEDER_RESOLUTION:
            raise ApiError(f"resolution: from 1 to {capture.MAX_FEEDER_RESOLUTION} dpi")
        chosen_device = str(options.get("device") or "").strip() or None
        scan_area = None if options.get("full_area") else capture.DEFAULT_SCAN_AREA_MM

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
            job.say(f"Scanning the feeder at {resolution} dpi"
                    + (" (full area)" if scan_area is None else "") + " ...")
            rows = capture.scan_into_library(
                self.library, batch, resolution, device, flip=bool(options.get("flip")),
                single_sided=bool(options.get("single_sided")), scan_area_mm=scan_area,
                on_process=lambda proc: setattr(job, "process", proc),
                stop_event=job.stop,
                on_progress=lambda done, total, _: job.say(f"Cropping {done} of {total} ..."))
            return self._added(rows, bool(options.get("second_look"))) + self._then_process(job, options, rows)
        return self.start(f"Scan into {batch}", work)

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
                on_progress=lambda done, total, _: job.say(f"Cropping {done} of {total} ..."))
            return self._added(rows, bool(options.get("second_look"))) + self._then_process(job, options, rows)
        return self.start(f"Import into {batch}", work)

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
                on_progress=lambda done, total, _: job.say(f"Cropping {done} of {total} ..."))
            summary = self._added(rows, bool(options.get("second_look")))
            shutil.rmtree(folder, ignore_errors=True)
            self._remove_failed_meta(folder.name)
            return summary + self._then_process(job, options, rows)
        return self.start(f"Retry {folder.name}", work)

    def delete_failed_scan(self, options: dict) -> dict:
        folder = self._failed_scan_folder(options.get("name") or "")
        shutil.rmtree(folder)
        self._remove_failed_meta(folder.name)
        return {"deleted": folder.name}

    def _then_process(self, job: Job, options: dict, rows: list[dict]) -> str:
        """What follows a scan when the library is set to go on by itself: the new cards are read and priced."""
        if not load_settings(self.library)["auto"]:
            return ""
        job.writes_catalogue = False   # the cards can be worked on from here on
        return "; " + self._process(job, options | {"batch": rows[0]["batch"]}, {row["card_id"] for row in rows})

    def _process(self, job: Job, options: dict, new: set[str] | None = None) -> str:
        """Read the unread cards, hold them against their sets, look their prices up, and say which to set aside.

        ``new`` are the cards that were just added: only they are named as cards to set aside. A
        model server that cannot be reached leaves the cards unread, and the rest is done all the same.
        """
        default_url, default_model = self._default_identify_endpoint()
        url = str(options.get("url") or default_url).strip()
        model = str(options.get("model") or default_model).strip()
        batch = str(options.get("batch") or "").strip() or None
        redo = bool(options.get("redo"))
        said = []
        _, rows = read_catalogue(self.library)
        scoped = [row for row in rows if batch is None or row["batch"] == batch]
        to_read = (scoped if redo else [row for row in scoped
                                        if not (row.get("card_code") or row.get("identify_note"))])
        if to_read:
            job.stoppable = True
            job.say(f"Reading {cards_of(len(to_read))} ...")
            try:
                read, _ = identify.identify_library(self.library, url, model, batch, redo=redo,
                                                    say=job.say, stop=job.stop.is_set)
                said.append(f"{sum(bool(row['card_code']) for row in read)} of {len(to_read)} identified")
            except identify.IdentifyError as error:
                # in full for whoever wants to know; in short: nothing is lost, the cards are read another time
                job.say(str(error))
                _, now = read_catalogue(self.library)
                left = sum(1 for row in now if (batch is None or row["batch"] == batch)
                           and not (row.get("card_code") or row.get("identify_note")))
                said.append(f"{cards_of(left)} could not be read yet, as the card readers did not answer: "
                            "they are read the next time")
            job.stoppable = False
        said += self._check_and_price(job)
        said += self._join_second_looks(job)

        settings = load_settings(self.library)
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
                notify(f"{cards_of(len(aside))} to set aside" + (f" from {batch}" if batch else ""),
                       ", ".join(cards[:6]) + (f" and {len(cards) - 6} more" if len(cards) > 6 else ""))
        elif new:
            said.append("none to set aside")
        return "; ".join(said)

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
        """Everything that follows a scan, for the cards that are in the library already."""
        batch = str(options.get("batch") or "").strip() or None
        name = f"Read and price ({batch})" if batch else "Read and price"
        return self.start(name, lambda job: self._process(job, options) or "Nothing to do",
                          writes_catalogue=False)

    def change_settings(self, options: dict) -> dict:
        with self.lock:
            return save_settings(self.library, options)

    def identify(self, options: dict) -> dict:
        default_url, default_model = self._default_identify_endpoint()
        url = str(options.get("url") or default_url).strip()
        model = str(options.get("model") or default_model).strip()
        batch = str(options.get("batch") or "").strip() or None

        def work(job: Job) -> str:
            job.stoppable = True
            job.say("Reading the cards ...")
            rows, _ = identify.identify_library(self.library, url, model, batch, bool(options.get("redo")),
                                                say=job.say, stop=job.stop.is_set)
            stopped = "Stopped: the cards that were read are saved. " if job.stop.is_set() else ""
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
            todo = [row for row in fronts if redo or not row.get("centering_worst")]
            job.say(f"Measuring the centring and condition of {cards_of(len(todo))} ...")
            done_count = 0

            def on_progress(index: int, total: int) -> None:
                nonlocal done_count
                done_count = index
                if index == total or index % 25 == 0:
                    job.say(f"Measured {index} of {total} ...")

            measured = measure_centering(self.library, todo, rows, stop=job.stop.is_set, on_progress=on_progress)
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
             "/api/identify": app.identify, "/api/assess": app.assess, "/api/cancel": lambda options: app.cancel(),
             "/api/prices": app.prices, "/api/prices/import": app.import_prices_csv,
             "/api/prices/api": app.fetch_prices_api, "/api/duplicates": app.decide_duplicates,
             "/api/duplicates/verify": app.verify_duplicate,
             "/api/kept_apart": app.set_kept_apart, "/api/triage": app.set_triage,
             "/api/failed_scans/retry": app.retry_failed_scan,
             "/api/failed_scans/delete": app.delete_failed_scan, "/api/backup": app.back_up,
             "/api/process": app.process, "/api/settings": app.change_settings,
             "/api/ai/batch_inspect": app.batch_ai_inspect, "/api/ai/config": app.update_ai_config,
             "/api/embeddings/index": app.index_embeddings}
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
                elif url.path == "/api/scanners":
                    self._json(app.list_scanners())
                elif url.path == "/api/failed_scans":
                    self._json(list_failed_scans(app.library))
                elif url.path == "/api/ai/status":
                    self._json(app.ai_status())
                elif url.path == "/api/embeddings/stats":
                    self._json(app.embeddings_stats())
                elif url.path == "/api/submission.csv":
                    self._send(
                        app.submission_csv(),
                        "text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="psa-submission.csv"'},
                    )
                elif (inspect_match := re.fullmatch(r"/api/card/([^/]+)/inspect", url.path)):
                    self._json(app.inspect_card(urllib.parse.unquote(inspect_match.group(1))))
                elif (ai_match := re.fullmatch(r"/api/card/([^/]+)/ai_inspect", url.path)):
                    self._json(app.get_ai_inspect(urllib.parse.unquote(ai_match.group(1))))
                elif (similar_match := re.fullmatch(r"/api/card/([^/]+)/similar", url.path)):
                    top_k_text = urllib.parse.parse_qs(url.query).get("top_k", [""])[0]
                    top_k = int(top_k_text) if top_k_text else 6
                    self._json(app.similar_cards(urllib.parse.unquote(similar_match.group(1)), top_k=top_k))
                elif (corner_match := re.fullmatch(r"/image/corner/([^/]+)/([^/]+)/([^/]+)", url.path)):
                    body, tag = app.corner_image(
                        urllib.parse.unquote(corner_match.group(1)),
                        urllib.parse.unquote(corner_match.group(2)),
                        urllib.parse.unquote(corner_match.group(3)),
                    )
                    self._send_jpeg_etag(body, tag)
                elif (heatmap_match := re.fullmatch(r"/image/heatmap/([^/]+)/([^/]+)", url.path)):
                    body, tag = app.heatmap_image(
                        urllib.parse.unquote(heatmap_match.group(1)),
                        urllib.parse.unquote(heatmap_match.group(2)),
                    )
                    self._send_jpeg_etag(body, tag)
                elif (relief_match := re.fullmatch(r"/image/surface_relief/([^/]+)", url.path)):
                    body, tag = app.surface_relief_image(urllib.parse.unquote(relief_match.group(1)))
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
                url = urllib.parse.urlsplit(self.path)
                path = url.path
                is_large = (
                    path in ("/api/upload", "/api/embeddings/search")
                    or re.fullmatch(r"/api/card/[^/]+/surface_sweep", path) is not None
                )
                limit = MAX_UPLOAD_BYTES if is_large else MAX_REQUEST_BYTES
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= limit:
                    raise ApiError("The request is too large", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                raw_payload = self.rfile.read(length)
                if path == "/api/embeddings/search":
                    content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                    if content_type.startswith(("image/", "application/octet-stream")) or (
                        content_type != "application/json" and _looks_like_raw_image(raw_payload)
                    ):
                        top_k_text = urllib.parse.parse_qs(url.query).get("top_k", [""])[0]
                        top_k = int(top_k_text) if top_k_text else 8
                        self._json(app.search_embeddings_bytes(raw_payload, top_k=top_k))
                        return
                    body = json.loads(raw_payload or b"{}")
                    if not isinstance(body, dict):
                        raise ApiError("A JSON object is expected")
                    self._json(app.search_embeddings(body))
                    return
                body = json.loads(raw_payload or b"{}")
                if not isinstance(body, dict):
                    raise ApiError("A JSON object is expected")
                card = re.fullmatch(
                    r"/api/card/([^/]+)(/rotate|/swap|/measure|/delete|/ai_inspect|/surface_sweep)?", path
                )
                if card and card.group(2) == "/swap":
                    self._json(app.swap_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/measure":
                    self._json(app.measure_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/delete":
                    self._json(app.delete_card(urllib.parse.unquote(card.group(1))))
                elif card and card.group(2) == "/rotate":
                    self._json(app.rotate_card(urllib.parse.unquote(card.group(1)), body.get("side"),
                                               int(body.get("degrees") or 0)))
                elif card and card.group(2) == "/ai_inspect":
                    self._json(app.ai_inspect_card(urllib.parse.unquote(card.group(1)), body))
                elif card and card.group(2) == "/surface_sweep":
                    self._json(app.surface_sweep_card(urllib.parse.unquote(card.group(1)), body))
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
                url: str = identify.DEFAULT_URL, token: str | None = None) -> ThreadingHTTPServer:
    library.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(
        (host, port),
        make_handler(CardApp(library, url), check_host=host in LOCAL_HOSTS, token=token),
    )
    server.daemon_threads = True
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
                        help="Address of the model server that Identify asks; several, separated by commas, share "
                             "the work (default: %(default)s)")
    parser.add_argument("--no_browser", action="store_true", help="Do not open the app in the browser")
    args = parser.parse_args(argv)
    host = "0.0.0.0" if args.lan else args.host

    try:
        server = make_server(args.library, host, args.port, args.url, token=args.token)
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
