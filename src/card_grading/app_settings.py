"""Settings, locks, endpoint monitors, upload registry, and background Job state for CardApp."""

from __future__ import annotations

import datetime
import itertools
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from decimal import ROUND_HALF_UP, Decimal
from http import HTTPStatus
from pathlib import Path

from card_grading import assess, capture, condition, confidence, duplicates, grader, identify, prices
from card_grading.capture import CATALOGUE_FILE

KEPT_APART_COLUMN = "kept_apart"
TRIAGE_COLUMN = "triage"
APP_COLUMNS = ["own_grade", "value", "rarity", "category", KEPT_APART_COLUMN, TRIAGE_COLUMN, *assess.CENTERING_COLUMNS,
               *condition.CONDITION_COLUMNS, confidence.EDGE_COLUMN, prices.SCAN_GRADE_COLUMN, *grader.AI_GRADE_COLUMNS,
               *duplicates.DUPLICATE_COLUMNS, duplicates.SECOND_LOOK_COLUMN, *prices.PRICE_COLUMNS]
MAX_FIELD_LENGTH = 200

DEFAULT_PORT = 8765
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
STATIC_DIR = Path(__file__).parent / "app_static"
INDEX_FILE = STATIC_DIR / "index.html"

SETTINGS_FILE = "settings.json"
DEFAULT_SETTINGS = {"fee": 25.0, "min_gain": 50.0, "keep_value": 5.0, "auto": True, "notify": True}
READER_URL, READER_MODEL = "reader_url", "reader_model"
GRADER_URL = "grader_url"
READER_CHECK_EVERY_SECONDS = 30.0

JOB_LOG_LINES = 200
SCAN_LANE, WORK_LANE = "scan", "work"
LANES = (SCAN_LANE, WORK_LANE)
PIPELINE_JOB, MEASURE_JOB = "Label and score", "Measure"
STEP_MEASURE, STEP_READ, STEP_PRICE, STEP_GRADE = "measure", "read", "price", "grade"
PIPELINE_START_SECONDS: float | None = 5.0
PIPELINE_RETRY_SECONDS: float | None = 60.0
PIPELINE_RETRY_MAX_SECONDS = 600.0
GRADE_SAVE_EVERY = 10
GRADE_MAX_FAILED_IN_A_ROW = 3

MAX_REQUEST_BYTES = 1_000_000
MAX_UPLOAD_BYTES = 50_000_000
MAX_UPLOAD_CARDS = 40
UPLOADS_FILE = "uploads.json"
UPLOADS_KEPT = 500
_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
APP_TOKEN_ENV = "CARD_GRADING_APP_TOKEN"
THUMBNAIL_CACHE_SIZE = 1000
_SAFE_CARD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _app_attr(name: str, default):
    """Look up a module-level setting on ``card_grading.app`` so test monkeypatches take effect."""
    mod = sys.modules.get("card_grading.app")
    return getattr(mod, name, default) if mod is not None else default


class ApiError(Exception):
    """A request that cannot be carried out; the message is shown in the app.

    ``card`` is the card as it stands: the page tells from it whether a change that was refused still holds.
    """

    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST, card: dict | None = None):
        super().__init__(message)
        self.status = status
        self.card = card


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


def _currency_setting(value: int | float) -> float:
    """Use one cent amount in the planner, client settings and each submission row."""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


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
            if (amount := _currency_setting(value)) < 1e9:
                loaded[name] = amount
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
        elif (isinstance(value, bool) or not isinstance(value, (int, float))
              or not 0 <= value < 1e9 or _currency_setting(value) >= 1e9):
            raise ApiError(f"{name}: an amount such as 25")
        settings[name] = value if isinstance(default, bool) else _currency_setting(value)
    kept = {name: settings[name] for name in DEFAULT_SETTINGS}
    kept |= {name: value for name, value in endpoints.items() if value}
    temporary = library / (SETTINGS_FILE + ".tmp")
    temporary.write_text(json.dumps(kept, indent=2) + "\n")
    temporary.replace(library / SETTINGS_FILE)
    return load_settings(library, reader_url, grader_url)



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



def list_failed_scans(library: Path, *, name: str | None = None) -> list[dict]:
    """Show interrupted transfers too, even when their settings are unreadable."""
    found = []
    if (library / capture.FAILED_SCANS_DIR).is_symlink():
        return []
    for path in library.glob(f"{capture.FAILED_SCANS_DIR}/*"):
        if name is not None and path.name != name:
            continue
        try:
            if path.is_symlink() or not path.is_dir() or not capture.is_saved_scan(path):
                continue
            review = False
            revision = ""
            try:
                meta = capture._load_failed_meta(library, path)
            except (capture.CaptureError, OSError, ValueError):
                meta, review = {}, True
            pages, incomplete, unassigned, missing = capture.scanner_evidence.saved_inventory(library, path, meta)
            if pages and not (incomplete or unassigned or missing or review):
                try:
                    revision = capture.scanner_evidence.saved_revision(library, path, meta)
                except (capture.CaptureError, OSError, ValueError):
                    review = True
            changed = path.stat().st_mtime
        except (FileNotFoundError, NotADirectoryError):   # removed just now, or a page by itself
            continue
        if pages or unassigned or missing or review:
            default_batch = meta.get("batch") or capture.failed_batch(path.name)
            pilot = (not revision and meta.get("pilot_cards") and isinstance(meta.get("load_id"), str)
                     and re.fullmatch("[0-9a-f]{32}", meta["load_id"]))
            target = meta.get("rescan_target") if revision and meta.get("load_id") and duplicates.pending(meta) else ""
            found.append((changed, {"name": path.name, "pages": pages, "batch": default_batch,
                                    **({"rescan_target": target} if isinstance(target, str) and target else {}),
                                    **({"review_required": True} if review else {}),
                                    **({"review_load_id": meta["load_id"]} if pilot else {}),
                                    **({"revision": revision} if revision else {}),
                                    **({"missing": missing} if missing else {}),
                                    **({"unassigned": unassigned, "incomplete": incomplete}
                                       if unassigned or incomplete else {}),
                                    "dpi": meta.get("dpi")}))
    return [scan for _, scan in sorted(found, key=lambda entry: entry[0], reverse=True)]


def known_uploads(library: Path) -> list[dict]:
    """The uploads that a library has taken in (see ``UPLOADS_FILE``), the oldest first; none without such a file."""
    try:
        stored = json.loads((library / UPLOADS_FILE).read_text())
    except (OSError, ValueError):
        return []
    uploads = stored.get("uploads") if isinstance(stored, dict) else None
    return [upload for upload in uploads or [] if isinstance(upload, dict) and isinstance(upload.get("id"), str)]


def remember_upload(library: Path, upload_id: str, batch: str, cards: int, request_sha256: str = "") -> None:
    """Note that the cards of an upload are in the library, so that it is not added again when it comes again."""
    uploads = [upload for upload in known_uploads(library) if upload["id"] != upload_id]
    uploads.append({"id": upload_id, "batch": batch, "cards": cards,
                    **({"request_sha256": request_sha256} if request_sha256 else {}),
                    "added_at": datetime.datetime.now().isoformat(timespec="seconds")})
    temporary = library / (UPLOADS_FILE + ".tmp")
    temporary.write_text(json.dumps({"uploads": uploads[-_app_attr('UPLOADS_KEPT', UPLOADS_KEPT):]}, indent=1) + "\n")
    temporary.replace(library / UPLOADS_FILE)


class Job:
    """A step that runs in the background: one at a time in each lane (see ``SCAN_LANE``)."""

    _numbers = itertools.count(1)

    def __init__(self, name: str, writes_catalogue: bool, upload_id: str = "", lane: str = WORK_LANE,
                 kind: str = "tool", automatic: bool = False, request_id: str = "", *, recovery_id: str = ""):
        self.number = next(self._numbers)
        self.name = name
        self.writes_catalogue = writes_catalogue
        # the name that the phone gave the upload that this job takes in; empty for any other job
        self.upload_id = upload_id
        # Job numbers restart with the process. Only the caller's confirmation identifies a physical pass.
        self.request_id = request_id
        # A saved addition consumes an earlier transfer, never a new feed request.
        self.recovery_id = recovery_id
        self.card_ids: list[str] = []  # cards saved by this job, even if another stack arrives in the same second
        self.run_id = ""
        self.quality_review: dict | None = None
        self.saved_scan = ""
        self.keep_load = threading.Event()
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

    def interrupt(self) -> None:
        """Have the job end as soon as it can, with the program that it waits for."""
        self.stop.set()
        process = self.process   # (which is over any moment)
        if process is not None:
            process.terminate()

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
                **({"saved_scan": self.saved_scan} if self.saved_scan else {}),
                **({"run_id": self.run_id} if self.run_id else {}),
                **({"request_id": self.request_id} if self.request_id else {}),
                **({"load_id": self.recovery_id} if self.recovery_id else {}),
                **({"quality_review": self.quality_review} if self.quality_review else {}),
                **({"card_ids": self.card_ids} if self.card_ids and self.state == "done" else {}),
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
            stale = time.monotonic() - self._asked > _app_attr("READER_CHECK_EVERY_SECONDS", READER_CHECK_EVERY_SECONDS)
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



def _check_batch(batch: str) -> None:
    try:
        capture.check_batch_name(batch)
    except capture.CaptureError as error:
        raise ApiError(str(error).replace("batch name", "box name")) from error
