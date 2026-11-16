"""A local web app for a card library: scan, identify, assess, label and train from the browser.

USAGE:
    card-grading-app --library ./my_cards

The app opens in the browser (http://localhost:8765) and works on one card library (see
``card-grading-scan``). Its buttons run the steps that the other commands run:

- Scan: scans the cards in the feeder, or imports a folder of scans, into a batch
- Identify: lets the vision model read the cards (``card-grading-identify``)
- Assess: measures the centring of every front and, with a trained model, estimates its grade
- Train: trains a grade model on the cards that you have given a grade of your own

Every card can be opened to correct what was read, to turn its images, and to fill in what no
command can know: your own grade, what the card is worth, how rare it is and a category of your
own. All of it is kept in the library's catalogue (``cards.csv``).

The app only listens on this computer unless ``--host`` says otherwise. It has no login: do not
make it reachable from a network that you do not trust.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import importlib.util
import io
import itertools
import json
import re
import shutil
import subprocess
import sys
import threading
import traceback
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from card_grading import assess, backup, capture, duplicates, identify, prices
from card_grading.capture import CATALOGUE_FILE
from card_grading.data import GRADES

DEFAULT_PORT = 8765
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
INDEX_FILE = Path(__file__).parent / "app_static" / "index.html"

# the columns that the app adds to the catalogue
GRADE_ESTIMATE_COLUMNS = ["grade_estimate", "grade_confidence"]
APP_COLUMNS = ["own_grade", "value", "rarity", "category", *assess.CENTERING_COLUMNS, *GRADE_ESTIMATE_COLUMNS,
               *duplicates.DUPLICATE_COLUMNS, *prices.PRICE_COLUMNS]
# what can be changed by hand; a change to one of the code's parts gives the card a new code
CODE_FIELDS = ("year", "brand", "card_number", "player")
EDITABLE_FIELDS = (*CODE_FIELDS, "team", "player_position", "status", "note", "own_grade", "value", "rarity",
                   "category", duplicates.DUPLICATE_COLUMN, *prices.PRICE_FIELDS)
MAX_FIELD_LENGTH = 200

# Folders of the library: the fronts of the cards with a grade of your own, in the layout that the
# training expects, and the training runs
TRAINING_DIR = "training_data"
MODELS_DIR = "models"
MODEL_FILE = "best_model.keras"
# fewer graded cards than this cannot be divided into training, validation and test images
MIN_GRADED_CARDS = 20
JOB_LOG_LINES = 200
THUMBNAIL_CACHE_SIZE = 1000


class ApiError(Exception):
    """A request that cannot be carried out; the message is shown in the app."""

    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


def read_catalogue(library: Path) -> tuple[list[str], list[dict]]:
    """The columns and rows of a library's catalogue; both empty when it has none yet."""
    path = library / CATALOGUE_FILE
    if not path.is_file():
        return [], []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def write_catalogue(library: Path, columns: list[str], rows: list[dict]) -> None:
    """Replace a library's catalogue, adding the app's columns to it."""
    columns = columns + [column for column in APP_COLUMNS if column not in columns]
    columns += [column for row in rows for column in row if column not in columns]
    capture.write_catalogue(library / CATALOGUE_FILE, columns, rows)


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
    return text.upper() if field in ("player", "brand", "card_number") else text


def measure_centering(library: Path, rows: list[dict]) -> int:
    """Fill in the centring columns of the rows from their front images. Returns how many could be measured."""
    measured = 0
    for row in rows:
        row.update(dict.fromkeys(assess.CENTERING_COLUMNS, ""))
        if row.get("front_file"):
            row.update(assess.centering_row(library / row["front_file"]))
            measured += bool(row["centering_worst"])
    return measured


def export_training_data(library: Path, rows: list[dict]) -> dict[int, int]:
    """Bring the library's training folder up to date with the cards that have a grade of your own.

    The front of every such card is copied into ``<library>/training_data`` under a name that
    holds its grade, where the training divides them into training and test images. Copies of
    cards that lost their grade, got another one or whose image changed are removed. A card that
    is a rescan of another one is left out: the same card twice would end up in both the training
    and the test images. Returns the number of cards for every grade.
    """
    base = library / TRAINING_DIR
    base.mkdir(parents=True, exist_ok=True)
    wanted = {f"PSA{row['own_grade']}_{row['card_id']}.jpg": library / row["front_file"] for row in rows
              if row.get("own_grade") and row.get("front_file") and (library / row["front_file"]).is_file()
              and row.get(duplicates.DUPLICATE_COLUMN) != duplicates.RESCAN}
    present = set()
    for path in base.rglob("*.jpg"):
        source = wanted.get(path.name)
        if source is None or source.stat().st_mtime > path.stat().st_mtime or path.name in present:
            path.unlink()
        else:
            present.add(path.name)
    for name, source in wanted.items():
        if name not in present:
            shutil.copyfile(source, base / name)
    counts = dict.fromkeys(GRADES, 0)
    for name in wanted:
        counts[int(name[3:name.index("_")])] += 1
    return counts


def find_models(library: Path) -> list[dict]:
    """The trained models of the library and of ``./logs``, the newest first."""
    files = [*(library / MODELS_DIR).glob(f"*/{MODEL_FILE}"), *Path("logs").glob(f"*/{MODEL_FILE}")]
    models = []
    for path in sorted(files, key=lambda path: path.stat().st_mtime, reverse=True):
        model = {"path": str(path), "name": f"{path.parent.parent.name}/{path.parent.name}"}
        try:
            results = json.loads((path.parent / "metrics.json").read_text())
            metrics = results.get("test") or results["validation"]
            model |= {"images": metrics["n_images"], "exact": metrics["exact"], "within_1": metrics["within_1"]}
        except (OSError, ValueError, KeyError):
            pass
        models.append(model)
    return models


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

    def say(self, line: str) -> None:
        self.log.append(line)
        del self.log[:-JOB_LOG_LINES]

    def as_dict(self) -> dict:
        return {"number": self.number, "name": self.name, "state": self.state, "message": self.message,
                "log": self.log[-JOB_LOG_LINES:], "cancellable": self.process is not None and self.state == "running"}


class CardApp:
    """The app's state: its library and the job that is running."""

    def __init__(self, library: Path):
        self.library = library
        self.job: Job | None = None
        self.lock = threading.RLock()
        self._thumbnails: dict[tuple, bytes] = {}

    # ---- what the app shows

    def state(self) -> dict:
        _, rows = read_catalogue(self.library)
        return {
            "library": str(self.library.resolve()),
            # the fingerprints are only of use to the duplicate check
            "cards": [{column: value for column, value in row.items() if column != duplicates.FINGERPRINT_COLUMN}
                      for row in rows],
            "job": self.job.as_dict() if self.job else None,
            "scanner": shutil.which("scanimage") is not None,
            "tensorflow": importlib.util.find_spec("tensorflow") is not None,
            "models": find_models(self.library),
            "defaults": {"resolution": capture.DEFAULT_RESOLUTION, "url": identify.DEFAULT_URL,
                         "model": identify.DEFAULT_MODEL, "min_graded": MIN_GRADED_CARDS},
        }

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
        if key not in self._thumbnails:
            with Image.open(path) as image:
                image = image.convert("RGB")
                image.thumbnail((width, width * 3))
                buffer = io.BytesIO()
                image.save(buffer, "JPEG", quality=85)
            if len(self._thumbnails) >= THUMBNAIL_CACHE_SIZE:
                self._thumbnails.clear()
            self._thumbnails[key] = buffer.getvalue()
        return self._thumbnails[key], tag

    # ---- changes to one card

    def _edit(self, card_id: str, change, new_code: bool = False) -> dict:
        """Apply ``change`` to the row of a card and save the catalogue. Returns the row.

        ``new_code`` says that the card's code may have changed, and with it which cards are the same.
        """
        with self.lock:
            if self.job and self.job.state == "running" and self.job.writes_catalogue:
                raise ApiError(f"Wait until '{self.job.name}' has finished: it is working on the catalogue",
                               HTTPStatus.CONFLICT)
            columns, rows = read_catalogue(self.library)
            row = next((row for row in rows if row["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            change(row)
            if new_code:
                duplicates.mark_same_codes(rows)
            write_catalogue(self.library, columns, rows)
            return row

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
                row["card_code"] = identify.card_code(*(row.get(field) or "" for field in CODE_FIELDS))
                # the card has been looked at: what the model could not read no longer needs a look
                row["identify_note"] = "" if row["card_code"] else "year, maker, card number or player is missing"
                row[identify.ALERT_COLUMN] = (identify.alert_for(row, identify.load_watchlist(self.library))
                                              if row.get("player") else "")
        return self._edit(card_id, change, new_code=any(field in cleaned for field in CODE_FIELDS))

    def rotate_card(self, card_id: str, side: str, degrees: int) -> dict:
        """Turn an image of a card clockwise by a quarter, half or three-quarter turn."""
        if side not in ("front", "back") or degrees not in (90, 180, 270):
            raise ApiError("side: front or back; degrees: 90, 180 or 270")

        def change(row: dict) -> None:
            if not row.get(f"{side}_file"):
                raise ApiError(f"The card has no {side} image")
            capture.keep_original(self.library, row[f"{side}_file"])
            path = self.library / row[f"{side}_file"]
            with Image.open(path) as image:
                dpi = image.info.get("dpi")
                turned = image.rotate(-degrees, expand=True)
            turned.save(path, quality=95, **({"dpi": dpi} if dpi else {}))
            if side == "front":
                measure_centering(self.library, [row])
        return self._edit(card_id, change)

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
            except (capture.CaptureError, identify.IdentifyError, prices.PriceError, backup.BackupError,
                    ApiError) as error:
                job.message, job.state = str(error), "failed"
            except Exception as error:   # shown in the app instead of ending the thread silently
                job.say(traceback.format_exc())
                job.message, job.state = f"{type(error).__name__}: {error}", "failed"

        threading.Thread(target=run, daemon=True).start()
        return job.as_dict()

    def cancel(self) -> dict:
        job = self.job
        if not job or job.state != "running" or job.process is None:
            raise ApiError("Nothing is running that can be stopped")
        job.cancelled = True
        job.process.terminate()
        return job.as_dict()

    def _added(self, rows: list[dict], batch: str) -> str:
        """Measure the centring of cards that were just added, and say what was added."""
        if not rows:
            raise ApiError("No cards were scanned")
        added = {row["card_id"] for row in rows}
        with self.lock:
            columns, catalogue = read_catalogue(self.library)
            measure_centering(self.library, [row for row in catalogue if row["card_id"] in added])
            write_catalogue(self.library, columns, catalogue)
        to_review = sum(row["status"] == capture.STATUS_REVIEW for row in rows)
        look_alikes = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
        return (f"{len(rows)} card(s) added to batch {batch}: {rows[0]['card_id']} to {rows[-1]['card_id']}"
                + (f"; {to_review} need a look" if to_review else "")
                + (f"; {look_alikes} look like a card that is already in the library" if look_alikes else ""))

    def scan(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
        resolution = int(options.get("resolution") or capture.DEFAULT_RESOLUTION)

        def work(job: Job) -> str:
            job.say(f"Scanning the feeder at {resolution} dpi ...")
            rows = capture.scan_into_library(self.library, batch, resolution, flip=bool(options.get("flip")),
                                             single_sided=bool(options.get("single_sided")))
            return self._added(rows, batch)
        return self.start(f"Scan into {batch}", work)

    def import_folder(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
        folder = Path(str(options.get("folder") or "")).expanduser()
        if not str(options.get("folder") or "").strip() or not folder.is_dir():
            raise ApiError(f"Not a folder: {folder}")

        def work(job: Job) -> str:
            job.say(f"Importing the scans in {folder} ...")
            return self._added(capture.import_folder(folder, self.library, batch, bool(options.get("single_sided"))),
                               batch)
        return self.start(f"Import into {batch}", work)

    def identify(self, options: dict) -> dict:
        url = str(options.get("url") or identify.DEFAULT_URL).strip()
        model = str(options.get("model") or identify.DEFAULT_MODEL).strip()
        batch = str(options.get("batch") or "").strip() or None

        def work(job: Job) -> str:
            job.say(f"Reading the cards with {model} at {url} ...")
            rows, alerts = identify.identify_library(self.library, url, model, batch, bool(options.get("redo")))
            if not rows:
                return f"No cards left to identify; {len(alerts)} on the watchlist"
            coded = sum(bool(row["card_code"]) for row in rows)
            return (f"{coded} of {len(rows)} card(s) identified, {len(rows) - coded} need a look; "
                    f"{len(alerts)} on the watchlist")
        return self.start("Identify", work)

    def assess(self, options: dict) -> dict:
        model = str(options.get("model") or "")
        if model and model not in {found["path"] for found in find_models(self.library)}:
            raise ApiError("That model is not one of the library's models")
        if model and importlib.util.find_spec("tensorflow") is None:
            raise ApiError("Estimating grades needs TensorFlow: pip install -e '.[train]'")

        def work(job: Job) -> str:
            _, rows = read_catalogue(self.library)
            fronts = [row for row in rows if row.get("front_file") and (self.library / row["front_file"]).is_file()]
            todo = [row for row in fronts if options.get("redo") or not row.get("centering_worst")]
            job.say(f"Measuring the centring of {len(todo)} card(s) ...")
            measured = measure_centering(self.library, todo)
            results = {row["card_id"]: {column: row[column] for column in assess.CENTERING_COLUMNS} for row in todo}
            message = f"Centring measured on {measured} of {len(todo)} card(s)"
            if model and fronts:
                job.say(f"Estimating the grades of {len(fronts)} card(s) ...")
                probabilities = assess.predict_grades(Path(model), [self.library / row["front_file"] for row in fronts])
                for row, grades in zip(fronts, assess.grade_rows(probabilities), strict=True):
                    results.setdefault(row["card_id"], {}).update(
                        grade_estimate=str(grades["grade"]), grade_confidence=grades["confidence"])
                message += f"; grades estimated for {len(fronts)} card(s)"
            with self.lock:   # read again: the estimates took a while
                columns, rows = read_catalogue(self.library)
                for row in rows:
                    row.update(results.get(row["card_id"], {}))
                same_before = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
                duplicates.mark_look_alikes(self.library, rows)
                duplicates.mark_same_codes(rows)
                write_catalogue(self.library, columns, rows)
            same = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
            if same != same_before:
                message += f"; {same} card(s) are the same as an earlier one"
            return message
        return self.start("Assess", work)

    def prices(self, options: dict) -> dict:
        def work(job: Job) -> str:
            job.say(f"Looking the identified cards up in the price guide ({prices.GUIDE_FILE}) ...")
            looked_up, found = prices.price_library(self.library, redo=bool(options.get("redo")), say=job.say)
            if not looked_up:
                return "No identified cards to look up: identify the cards first"
            return f"{looked_up} card(s) looked up, {found} of them in the price guide"
        return self.start("Prices", work)

    def decide_duplicates(self, options: dict) -> dict:
        """Say of several look-alikes at once that they are rescans, other copies, or undecided."""
        decision = clean_field(duplicates.DUPLICATE_COLUMN, options.get("duplicate"))
        wanted = options.get("card_ids")
        if not isinstance(wanted, list) or not wanted:
            raise ApiError("card_ids: the cards to decide")
        with self.lock:
            if self.job and self.job.state == "running" and self.job.writes_catalogue:
                raise ApiError(f"Wait until '{self.job.name}' has finished: it is working on the catalogue",
                               HTTPStatus.CONFLICT)
            columns, rows = read_catalogue(self.library)
            changed = [row for row in rows if row["card_id"] in set(map(str, wanted))
                       and row.get(duplicates.SAME_AS_COLUMN)]
            for row in changed:
                row[duplicates.DUPLICATE_COLUMN] = decision
            write_catalogue(self.library, columns, rows)
        return {"changed": len(changed)}

    def back_up(self, options: dict) -> dict:
        folder = str(options.get("folder") or "").strip()
        if not folder:
            raise ApiError("Give the folder that the backup goes into")

        def work(job: Job) -> str:
            job.say(f"Copying the library to {folder} ...")
            copied, total = backup.back_up(self.library, Path(folder))
            return f"Backup is up to date: {copied} of {total} file(s) copied to {folder}"
        return self.start("Backup", work, writes_catalogue=False)

    def train(self, options: dict) -> dict:
        if importlib.util.find_spec("tensorflow") is None:
            raise ApiError("Training needs TensorFlow: pip install -e '.[train]'")
        epochs = int(options.get("epochs") or 15)
        if not 1 <= epochs <= 200:
            raise ApiError("epochs: from 1 to 200")
        _, rows = read_catalogue(self.library)
        graded = sum(bool(row.get("own_grade")) for row in rows)
        if graded < MIN_GRADED_CARDS:
            raise ApiError(f"Give at least {MIN_GRADED_CARDS} cards a grade of your own first ({graded} so far)")

        def work(job: Job) -> str:
            counts = export_training_data(self.library, rows)
            job.say("Cards per grade: " + ", ".join(f"{grade}: {count}" for grade, count in counts.items()))
            command = [sys.executable, "-u", "-m", "card_grading.training", "--base_path",
                       str(self.library / TRAINING_DIR), "--log_root", str(self.library / MODELS_DIR),
                       "--n_epochs", str(epochs)]
            job.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in job.process.stdout:
                if line.strip():
                    job.say(line.rstrip())
            if job.process.wait() != 0:
                raise ApiError("Training was stopped" if job.cancelled else
                               f"Training failed: {job.log[-1] if job.log else 'no output'}")
            return "Training finished: the model can now be chosen under Assess"
        return self.start("Train", work, writes_catalogue=False)


def _check_batch(batch: str) -> None:
    try:
        capture.check_batch_name(batch)
    except capture.CaptureError as error:
        raise ApiError(str(error)) from error


def make_handler(app: CardApp, check_host: bool = True) -> type[BaseHTTPRequestHandler]:
    """The request handler of an app. ``check_host`` refuses requests that were not addressed to this computer."""
    posts = {"/api/scan": app.scan, "/api/import": app.import_folder, "/api/identify": app.identify,
             "/api/assess": app.assess, "/api/train": app.train, "/api/cancel": lambda options: app.cancel(),
             "/api/prices": app.prices, "/api/duplicates": app.decide_duplicates, "/api/backup": app.back_up}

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

        def _allowed(self) -> bool:
            """Whether the request is the app's own: a page of another site must not be able to use it."""
            host = self.headers.get("Host", "")
            name = host.rsplit(":", 1)[0].strip("[]") if not host.startswith("[") else host[1:host.index("]")]
            if check_host and name not in LOCAL_HOSTS:
                return False
            origin = self.headers.get("Origin")
            return origin is None or urllib.parse.urlsplit(origin).netloc == host

        def _handle(self, respond) -> None:
            try:
                if not self._allowed():
                    raise ApiError("Not allowed from here", HTTPStatus.FORBIDDEN)
                respond()
            except ApiError as error:
                self._json({"error": str(error)}, error.status)
            except (ValueError, TypeError, KeyError) as error:
                self._json({"error": f"Bad request: {error}"}, HTTPStatus.BAD_REQUEST)

        def do_GET(self) -> None:   # noqa: N802 - the name is BaseHTTPRequestHandler's
            url = urllib.parse.urlsplit(self.path)

            def respond() -> None:
                if url.path == "/":
                    self._send(INDEX_FILE.read_bytes(), "text/html; charset=utf-8")
                elif url.path == "/api/state":
                    self._json(app.state())
                elif url.path == "/api/job":
                    self._json(app.job.as_dict() if app.job else None)
                elif url.path.startswith("/image/"):
                    width = urllib.parse.parse_qs(url.query).get("w", [""])[0]
                    body, tag = app.image(urllib.parse.unquote(url.path[len("/image/"):]),
                                          min(int(width), 2000) if width else None)
                    if self.headers.get("If-None-Match") == tag:
                        self.send_response(HTTPStatus.NOT_MODIFIED)
                        self.end_headers()
                    else:
                        self._send(body, "image/jpeg", headers={"ETag": tag})
                else:
                    raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            self._handle(respond)

        def do_POST(self) -> None:   # noqa: N802
            def respond() -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if not isinstance(body, dict):
                    raise ApiError("A JSON object is expected")
                card = re.fullmatch(r"/api/card/([^/]+)(/rotate)?", self.path)
                if card and card.group(2):
                    self._json(app.rotate_card(urllib.parse.unquote(card.group(1)), body.get("side"),
                                               int(body.get("degrees") or 0)))
                elif card:
                    self._json(app.update_card(urllib.parse.unquote(card.group(1)), body))
                elif self.path in posts:
                    self._json(posts[self.path](body))
                else:
                    raise ApiError("Not found", HTTPStatus.NOT_FOUND)
            self._handle(respond)

    return Handler


def make_server(library: Path, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    library.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((host, port), make_handler(CardApp(library), check_host=host in LOCAL_HOSTS))
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="A local web app to scan, identify, assess and label a card library")
    parser.add_argument("-l", "--library", type=Path, required=True,
                        help="Folder of the card library (created when it does not exist)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port to listen on (default: %(default)s)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address to listen on (default: %(default)s, this computer only). The app has no login: "
                             "only open it to a network that you trust")
    parser.add_argument("--no_browser", action="store_true", help="Do not open the app in the browser")
    args = parser.parse_args(argv)

    try:
        server = make_server(args.library, args.host, args.port)
    except OSError as error:
        raise SystemExit(f"Could not listen on {args.host}:{args.port} ({error}). Is the app already running? "
                         "Otherwise choose another --port.") from error
    address = f"http://{'localhost' if args.host in LOCAL_HOSTS else args.host}:{server.server_address[1]}"
    print(f"Card library {args.library} is open at {address} (Ctrl+C stops the app)")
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
