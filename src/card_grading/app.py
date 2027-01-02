"""A local web app for a card library: scan, identify, check sets, assess condition and price from the browser.

USAGE:
    card-grading-app --library ./my_cards

The app opens in the browser (http://localhost:8765) and works on one card library (see
``card-grading-scan``). Core helpers are split across ``app_settings``, ``app_cards``,
``app_card_ops``, ``app_pipeline``, and ``app_http``, with public symbols re-exported here
for backwards compatibility.
"""

from __future__ import annotations

# ruff: noqa: F401 - re-exports public symbols from split app_* modules for compatibility
import gzip
import hashlib
import json
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from contextlib import suppress
from http import HTTPStatus
from pathlib import Path

from card_grading import (
    activity,
    assess,
    backup,
    capture,
    capture_quality,
    card_driver,
    catalogue,
    cleanup,
    condition,
    copy_positions,
    dashboard,
    duplicates,
    evidence_checks,
    grader,
    grading_center,
    guide_cache,
    guided,
    identify,
    identity_drafts,
    identity_review,
    inbox,
    library_state,
    load_history,
    local_reader,
    measurement_review,
    miscut,
    offline,
    pricedb,
    prices,
    protection,
    quick_review,
    rescan_center,
    scan_backing,
    scans,
    sets,
    specimens,
    storage,
)
from card_grading.app_card_ops import CardOpsMixin
from card_grading.app_cards import (
    CODE_FIELDS,
    CORNER_CROP_FRACTION,
    EDITABLE_FIELDS,
    GRADES,
    KEPT_APART_COLUMN,
    MAX_FIELD_LENGTH,
    MEASURE_COLUMNS,
    SUBMISSION_COLUMNS,
    TRIAGE_COLUMN,
    TRIAGE_VALUES,
    borders_apart,
    card_view,
    cards_of,
    clean_field,
    closer_look,
    finest_scans,
    fix_sides,
    for_review,
    is_stale,
    is_unread,
    ladder,
    load_places,
    measure_centering,
    measured_row,
    money,
    needs_look,
    photo_groups,
    same_card,
    set_aside,
    sides_changed,
    submission,
    worth,
)
from card_grading.app_http import main, make_handler, make_server
from card_grading.app_pipeline import PipelineMixin
from card_grading.app_settings import (
    _UPLOAD_ID_RE,
    APP_COLUMNS,
    APP_TOKEN_ENV,
    DEFAULT_PORT,
    DEFAULT_SETTINGS,
    GRADE_MAX_FAILED_IN_A_ROW,
    GRADE_SAVE_EVERY,
    GRADER_URL,
    INDEX_FILE,
    JOB_LOG_LINES,
    LANES,
    LOCAL_HOSTS,
    MAX_REQUEST_BYTES,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_CARDS,
    MEASURE_JOB,
    PIPELINE_JOB,
    PIPELINE_RETRY_MAX_SECONDS,
    PIPELINE_RETRY_SECONDS,
    PIPELINE_START_SECONDS,
    READER_CHECK_EVERY_SECONDS,
    READER_MODEL,
    READER_URL,
    SCAN_LANE,
    SETTINGS_FILE,
    STATIC_DIR,
    STEP_GRADE,
    STEP_MEASURE,
    STEP_PRICE,
    STEP_READ,
    THUMBNAIL_CACHE_SIZE,
    UPLOADS_FILE,
    UPLOADS_KEPT,
    WORK_LANE,
    ApiError,
    Job,
    LibraryLock,
    _check_batch,
    _endpoint_setting,
    _EndpointMonitor,
    _safe_card_id,
    _stored_settings,
    known_uploads,
    list_failed_scans,
    load_settings,
    notify,
    read_catalogue,
    remember_upload,
    save_settings,
    write_catalogue,
)
from card_grading.capture import CATALOGUE_FILE

# how long the library waits for its set lists and prices before it opens without them (see ``guide_version``)
GUIDE_WAIT_SECONDS = 0.5


def _upload_digest(batch, options, decoded, pairing, replacements):
    """Bind a retry to the source bytes, ordered pairs and the sender's original choices."""
    def digest(raw):
        return hashlib.sha256(raw).hexdigest() if raw is not None else None

    intent = {
        "batch": batch.casefold(), "pairing": pairing, "protected": options.get("protected", False),
        "preserve_sides": options.get("preserve_sides") is True,
        "single_sided": bool(options.get("single_sided")), "second_look": bool(options.get("second_look")),
        "check_before_add": bool(options.get("check_before_add")),
        "target": [options.get(f"rescan_{field}") or "" for field in ("target", "stamp", "code", "step")],
        "cards": [(digest(front), digest(back), replaced)
                  for (front, back), replaced in zip(decoded, replacements, strict=True)],
    }
    return hashlib.sha256(json.dumps(intent, sort_keys=True, allow_nan=False).encode()).hexdigest()


class CardApp(CardOpsMixin, PipelineMixin):
    """The app's state: its library and the job that is running."""

    def __init__(self, library: Path, url: str = identify.DEFAULT_URL,
                 grader_url: str = grader.DEFAULT_GRADER_URL):
        catalogue.recover_backup(library)
        self.library = library
        self.mac_reader: Path | None = None
        self.mac_reader_only = False
        self.url = url   # the model server(s) that read the cards, until the library's settings name others
        self.grader_url = grader_url
        # the job of each lane: the one that is running there, or the last that did (see ``SCAN_LANE``)
        self.jobs: dict[str, Job | None] = dict.fromkeys(LANES)
        self._feed_session = uuid.uuid4().hex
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
        self._inspection_lock = threading.Lock()
        if (library / catalogue.CATALOGUE_DB_FILE).exists():
            with self.lock:
                with suppress(capture.CaptureError, OSError):
                    capture.recover_import(library)  # A conflict blocks an import, never the rest of the library.
                activity.recover(library)
        self._thumbnails: dict[tuple, bytes] = {}
        self._thumbnails_lock = threading.Lock()
        # the thread that makes the guide behind the scenes, whether a state went out without it, and how often
        # it came in after that (see ``guide_version``)
        self._guide_maker: threading.Thread | None = None
        self._guide_maker_lock = threading.Lock()
        self._guide_missed = False
        self._late_guides = 0
        self._reader_monitor = _EndpointMonitor({"url": "", "model": ""})
        # the reader (its address and model) that was found to take questions and answer none
        self._reader_silent: tuple[str, str] | None = None
        self._grader_monitor = _EndpointMonitor({
            "url": "", "model": grader.DEFAULT_GRADER_MODEL, "temperature": None, "epoch": None, "best_val_mae": None,
        })
        # the set lists and prices as the phone keeps them (see ``guide``): what they were made from, the
        # answer and its version
        self._guide: tuple[tuple, bytes, str] | None = None
        self._guide_gzip: bytes | None = None
        self._guide_lock = threading.Lock()
        self._price_stats = pricedb.StatsCache()
        self._display = library_state.DisplayCache()
        self._queue_preview: library_state.QueuePreview | None = None
        self._poll_lock = threading.Lock()

    def settings(self) -> dict:
        """The library's settings (see ``load_settings``)."""
        settings = load_settings(self.library, self.url, self.grader_url)
        if self.mac_reader_only:
            # Saved URLs override command-line defaults. Mask them on every read,
            # even when the library was edited after this process started.
            settings.update({READER_URL: "", READER_MODEL: "", GRADER_URL: "", "auto": False})
        return settings

    def require_external_services(self) -> None:
        if self.mac_reader_only:
            raise ApiError("Mac reader only is on. Use Identify cards to read saved pairs and Prices for the "
                           "local guide. External services are off for this session.", HTTPStatus.CONFLICT)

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
        if self.mac_reader_only:
            return {"reachable": False, "url": "", "model": "", "checked_at": "",
                    "detail": "Use Identify cards to read saved pairs on this Mac."}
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
        if self.mac_reader_only:
            return {"reachable": False, "url": "", "model": "", "checked_at": "", "temperature": None,
                    "epoch": None, "best_val_mae": None, "detail": "The AI grader is off for this Mac session."}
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
                "validation_parity": health.get("validation_parity") is True,
                "best_val_mae": mae,
            }

        return self._grader_monitor.snapshot((url,), {"url": url, "model": grader.DEFAULT_GRADER_MODEL},
                                             probe, refresh=refresh)

    # ---- what the phone keeps for when the Mac is out of reach

    def guide(self, *, compressed: bool = False) -> tuple[bytes, str]:
        """The set lists with their prices as the phone keeps them (see ``offline.guide_export``), and their version.

        They are made again only when a file that they come from has changed: the app's state
        names their version every few seconds.
        """
        try:
            # An edited CSV is taken in first, which alone would make the guide look out of date again. That needs the
            # library's lock. Whoever waits below may hold it, so that nothing may ask for it from there on
            pricedb.ensure_synced(self.library)
            made_from = offline.signature(self.library)
            with self._guide_lock:
                if self._guide is None or self._guide[0] != made_from:
                    self._guide = (made_from, *guide_cache.load(self.library, made_from))
                    self._guide_gzip = None
                if compressed:
                    # Only a download needs gzip. Version checks and local searches use the original JSON.
                    if self._guide_gzip is None:
                        self._guide_gzip = gzip.compress(self._guide[1], compresslevel=1, mtime=0)
                    return self._guide_gzip, self._guide[2]
                return self._guide[1], self._guide[2]
        except (pricedb.PriceDbError, prices.PriceError) as error:
            raise ApiError(str(error), HTTPStatus.INTERNAL_SERVER_ERROR) from error

    def await_guide(self) -> None:
        """Wait until the lists are there. Whoever looks at them under the library's lock calls this before it takes
        that, or nobody could decide on a card until they are made."""
        with suppress(ApiError, OSError):
            self.guide()

    def guide_version(self) -> str:
        """The version of the set lists and prices that ``/api/guide`` hands out; empty when there are none (yet).

        Complete price lists take many seconds to put together, and the library opens without waiting for that:
        a thread of its own does it. Whoever starts it waits a moment, since small lists are there at once. After
        that the last known version is named, and ``library_revision`` changes when the new one comes in.
        """
        with suppress(ApiError, OSError):
            return self.guide_at_hand()[1]
        with self._guide_maker_lock:
            waits = self._guide_maker is None or not self._guide_maker.is_alive()
            if waits:
                self._guide_maker = threading.Thread(target=self._make_guide, daemon=True)
                self._guide_maker.start()
            maker = self._guide_maker
        if waits:
            maker.join(GUIDE_WAIT_SECONDS)
        with self._guide_maker_lock:
            with suppress(ApiError, OSError):
                return self.guide_at_hand()[1]
            self._guide_missed = self._guide_missed or maker.is_alive()
            return self._guide[2] if self._guide else ""

    def _make_guide(self) -> None:
        with suppress(ApiError, OSError):
            self.guide()
            with self._guide_maker_lock:
                self._late_guides += self._guide_missed
                self._guide_missed = False

    def guide_at_hand(self) -> tuple[bytes, str]:
        """``guide`` for what cannot wait until it is made, like the app's state. Fails when it is not there."""
        kept = self._guide
        if kept is None or kept[0] != offline.signature(self.library):
            raise ApiError("The set lists and prices are still being put together.", HTTPStatus.SERVICE_UNAVAILABLE)
        return kept[1], kept[2]

    # ---- what the app shows

    def library_revision(self) -> str:
        return self._library_snapshot()[0]

    def _library_snapshot(self) -> tuple[str, bytes | None]:
        # Until initial migration (or in mirror mode), a spreadsheet can still change the library.
        revision = catalogue.revision(self.library)
        media, files = library_state.media_snapshot(self.library, revision)
        inputs = (dashboard.source(self.library)["key"], revision, media,
                  catalogue._csv_signature(self.library / CATALOGUE_FILE) if catalogue.csv_mirror() or not revision
                  else None,
                  catalogue._csv_signature(self.library / SETTINGS_FILE), offline.signature(self.library),
                  self._late_guides)
        return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()[:24], files

    def review_cards(self, rows, settings, places, *, holds=None, price_issues=None, copies=None, shared=None,
                     notices=None, retained=None):
        """Use the same scan and identity safeguards in Home and the grading planner."""
        copies = copies or copy_positions.Inventory(self.library, rows)
        finest = finest_scans(copies.rows)
        photos = photo_groups(copies.rows)
        shared = activity.shared_images(self.library, rows) if shared is None else shared
        if holds is None:
            retained = set()
            holds = evidence_checks.holds(self.library, rows, grading=True, shared_images=shared, retained=retained)
        if price_issues is None:
            price_issues = prices.price_issues(self.library, rows, holds=holds)
        cards = [card_view(row, settings, places, finest, has_photo=row["card_id"] in photos,
                           hold=holds.get(row["card_id"], ""), price_issues=price_issues) for row in copies.rows]
        specimens.enrich(self.library, rows, cards, settings, price_issues=price_issues)
        if notices is None:
            notices = identity_review.review_notices(self.library, rows)
        return self._review_details(rows, cards, copies, holds, shared, notices, retained=retained)

    def _display_cards(self, rows, settings, places, copies):
        """Create the read-only card projection. Keep job, device and queue state live."""
        shared_keys = activity.shared_issues(self.library, rows)
        shared = set(shared_keys)
        pages = evidence_checks.review_pages(self.library, rows)
        # A malformed catalogue with duplicate IDs needs the identity subsystem's
        # synthetic IDs. The ordinary case can reuse the exact same page review.
        ids = {row["card_id"] for row in rows}
        disputed = duplicates.linked_owners(rows, pages[0]) if len(ids) == len(rows) else None
        notices = identity_review.review_notices(self.library, rows, direct=shared_keys, disputed=disputed)
        retained = set()
        holds = evidence_checks.holds(self.library, rows, grading=True, shared_images=shared, retained=retained,
                                      pages=pages)
        price_issues = prices.price_issues(self.library, rows, holds=holds)
        cards, records, identities, rescans, checks = self.review_cards(
            rows, settings, places, holds=holds, price_issues=price_issues, copies=copies, shared=shared,
            notices=notices, retained=retained)
        # A repeated file pair is a clue for inspection only. Keep it outside
        # the catalogue, match candidates, action payloads and selection state.
        comparisons = duplicates.file_comparisons(rows, holds=holds)
        for view in cards:
            if other := comparisons.get(view["card_id"]):
                view["same_files_as"] = other
        kept = [row for row in copies.rows if duplicates.original(row)]
        inventory = [for_review(prices.checked_quote(row, price_issues), holds.get(row["card_id"], ""))
                     for row in copies.rows]
        try:
            held = sets.inventory(inventory, sets.load_checklist(self.library))
        except sets.SetError:
            held = None  # Retry the next time, even if the library revision is unchanged.
        away = {view["card_id"] for view in cards if view["grading_status"] == "submitted"}
        totals = {"cards": len(kept), "value": money(sum(worth(r) for r in inventory if duplicates.original(r)))}
        outgoing = submission([prices.checked_quote(row, price_issues) for row in kept if row["card_id"] not in away],
                              settings["fee"], holds, photos=photo_groups(rows),
                              conflicts={v["card_id"] for v in cards if v.get("grading_conflict")})
        stale_ids = measurement_review.review_ids(self.library, rows, records, holds)
        stale = Counter(row.get("batch", "") for row in kept if row["card_id"] in stale_ids)
        # Only remember eligibility, never a running queue or the contents of a worker's retry list.
        candidates = self.waiting(rows, holds=holds, shared=shared, all_candidates=True)
        eligible = self._candidate_positions(rows, candidates)
        return cards, library_state.Review(records, identities, rescans, checks, notices, holds, price_issues, shared,
                                           eligible, totals, outgoing, dict(stale), held)

    @staticmethod
    def _candidate_positions(rows, candidates):
        indices = {id(row): i for i, row in enumerate(rows)}
        return {step: tuple(indices[id(row)] for row in group) for step, group in candidates.items()}

    def _remember_queue(self, revision, files, stamp, rows, eligible):
        if files is None or stamp is None or stamp != library_state.queue_stamp(self.library):
            return
        preview = self._queue_preview
        if preview and preview.matches(self.library, revision, files, stamp):
            return
        ids = [{"card_id": row["card_id"]} for row in rows]
        self._queue_preview = library_state.QueuePreview(revision, files, stamp, ids, eligible)

    def _display_waiting(self, rows: list[dict], eligible: dict[str, tuple[int, ...]]) -> dict[str, list[dict]]:
        """Apply live worker decisions to the display only. The pipeline always reads its own candidates."""
        pending = {}
        for step, positions in eligible.items():
            if step == STEP_PRICE and not self._price_retry.is_file():
                continue
            skipped = self._gave_up.get(step, ())
            pending[step] = [rows[i] for i in positions if rows[i]["card_id"] not in skipped]
        return pending

    def state(self, *, changes: library_state.CardChanges | None = None, base: str = "") -> dict:
        # Sample before reading. A concurrent edit can cause an extra refresh but can
        # never make an outdated snapshot look as current as the subsequent poll.
        revision, files = self._library_snapshot()
        # A terminal job unlocks actions on the returned cards. Take both job
        # views before the catalogue so a commit during view assembly can only
        # leave the reader looking busy until the next poll, never the reverse.
        jobs, last_job = self._job_snapshot(revision)
        guide_version = self.guide_version()
        stamp = library_state.queue_stamp(self.library)
        _, rows = read_catalogue(self.library)
        groups = load_history._groups(self.library, rows)
        settings, places = self.settings(), load_places(rows, self.library, groups=groups)
        copies = copy_positions.Inventory(self.library, rows)
        # A missing receipt and a verified conflict can share the same stored rows.
        # Resolve held copies on every read, including whether separation is available.
        key = None if copies.blocked else library_state.display_key(
            self.library, revision, guide_version, settings, rows, files=files)
        cached = self._display.get(key)
        if cached is not None:
            projection, fingerprints = cached
        else:
            fingerprints = None
            projection = self._display_cards(rows, settings, places, copies)
            if key is not None and projection[1].sets is not None:
                current, files = self._library_snapshot()
                if revision == current and key == library_state.display_key(
                        self.library, current, guide_version, settings, rows, files=files):
                    fingerprints = self._display.store(key, projection)
        cards, review = projection
        if key is not None and fingerprints is not None:
            self._remember_queue(revision, key.files, stamp, rows, review.eligible)
        identities, rescans, checks = review.identities, review.rescans, review.checks
        try:
            db_stats = pricedb.stats(self.library, cache=self._price_stats)
        except pricedb.PriceDbError:
            db_stats = {"sets": 0, "guide_rows": 0, "checklist_rows": 0, "psa8_rows": 0, "has_token": False,
                        "last_import": ""}
        if self.mac_reader is not None:
            local_reader.annotate(self, identities, rows, settings)
            local_reader.offer_rescans(self.library, rows, rescans)
            identities["mac_reader_only"] = self.mac_reader_only
        with catalogue.review_reads(self.library):
            session = guided.view(self.library, rows)
            home = dashboard.summary(self.library, copies.rows, identities, rescans, session, checks)
            requests = measurement_review.requests(self.library, rows)
            home["cleanup"] = cleanup.view(self, rows, identities, checks, requests, places, shared_keys=review.notices)
            waiting = self._display_waiting(rows, review.eligible)
            home["loads"] = load_history.history(self.library, cards, identities, waiting, groups=groups)
            # The card views already carry the saved row versions in catalogue order.
            # Copy plans can project a different position. Bind those directly to the stored rows.
            versions = None if copies.plans or copies.blocked else [card["edit_version"] for card in cards]
            home["inbox"] = inbox.view(
                self.library, rows, cards, identities, checks, requests, home["loads"],
                shared_keys=review.notices, versions=versions)
            home["quick_review"] = quick_review.summary(self.library)
            home["grading_center"] = grading_center.summary(self.library)
            recent = activity.recent(self.library)
        home["storage"] = storage.view(cards, home["inbox"], rescans, review.records)
        state = {
            "library": str(self.library.resolve()),
            "activity": recent,
            "mac_reader_only": self.mac_reader_only,
            "home": home,
            "cards": cards,
            "rescan_center": rescans,
            "guided_rescans": True,
            "rescan_session": session,
            "identity_queue": identities,
            "scan_repairs": checks,
            "settings": settings,
            # whether the card reader and AI grader answer, as last found
            "reader": self.reader_state(),
            "grader": self.grader_state(),
            # what the library holds (a rescan is no further card), and what the cards to send in come to
            "totals": review.totals,
            "submission": review.submission,
            # cards whose grade from the scan may rest on corners that no scan showed: measure them again
            "stale_measurements": sum(review.stale.values()),
            "stale_by_batch": review.stale,
            # what the library holds of every set that it has cards of, and what is missing
            "sets": review.sets or [],
            "price_db": db_stats,
            # which set lists and prices ``/api/guide`` has: the phone asks for them again when this changes
            "guide_version": guide_version,
            # the job of each lane, and the cards that wait to be measured, read and graded behind the scenes
            "jobs": jobs,
            "queue": self.queue_state(rows, settings, waiting=waiting),
            # (for an app that knows of one job only)
            "job": last_job,
            "scanner": capture.scanner_installed(),
            "failed_scans": list_failed_scans(self.library),
            "set_aside_scans": capture.set_aside_scans(self.library),
            # whether this computer can show a notification of cards to set aside (see ``notify``)
            "can_notify": sys.platform == "darwin" and shutil.which("osascript") is not None,
            # what the app was started with: the reader's address and model are the library's settings now
            "defaults": {"resolution": capture.DEFAULT_RESOLUTION, "url": self.url,
                         "model": identify.DEFAULT_MODEL, "grader_url": self.grader_url,
                         "grader_model": grader.DEFAULT_GRADER_MODEL},
        }
        return changes.encode(state, base, fingerprints=fingerprints) if changes is not None else state

    def jobs_view(self, revision: str | None = None) -> dict:
        """The job of each lane as the apps get it: the one that is running there, or the last that did."""
        return self._job_snapshot(revision)[0]

    def _poll_candidates(self, revision, files, stamp):
        """Bracket the review with matching file and catalogue checks, even before the first display."""
        _, rows = read_catalogue(self.library)
        before = None
        if rows and stamp and catalogue.revision(self.library):
            before = library_state.projection_files(self.library, rows, files)
        eligible = self._candidate_positions(rows, self.waiting(rows, all_candidates=True))
        if before is not None and not copy_positions.Inventory(self.library, rows).blocked:
            current, files = self._library_snapshot()
            if revision == current and before == library_state.projection_files(self.library, rows, files):
                self._remember_queue(revision, before, stamp, rows, eligible)
        return rows, eligible

    def job_progress(self) -> dict:
        """The complete /api/jobs reply, including the live queue that the browser displays."""
        # A phone can start polling before the first state arrives. Let a burst of
        # cold polls share one evidence review, independently of the pipeline lock.
        with self._poll_lock:
            revision, files = self._library_snapshot()
            jobs = self.jobs_view(revision)
            stamp = library_state.queue_stamp(self.library)
            preview = self._queue_preview
            if preview and preview.matches(self.library, revision, files, stamp):
                rows, eligible = preview.rows, preview.eligible
            else:
                rows, eligible = self._poll_candidates(revision, files, stamp)
        waiting = self._display_waiting(rows, eligible)
        return jobs | {"queue": self.queue_state(rows, waiting=waiting)}

    def _job_snapshot(self, revision: str | None) -> tuple[dict, dict | None]:
        with self.lock:
            jobs = {lane: job.as_dict() if (job := self.jobs[lane]) else None for lane in LANES}
            selected = self.job
            single = jobs[selected.lane] if selected else None
            # Use this snapshot. A worker can finish before the response is assembled.
            scan = jobs[SCAN_LANE]
            feeder_revision = "" if scan and scan["state"] == "running" else self._feed_revision()
        return jobs | {"revision": revision or self.library_revision(), "feeder_revision": feeder_revision}, single

    def waiting(self, rows: list[dict], *, holds=None, shared=None,
                all_candidates: bool = False) -> dict[str, list[dict]]:
        """The cards that wait for each step that is done behind the scenes: to be measured, read and graded.

        A card that a step could do nothing with (an image that cannot be opened, say) does not
        wait for it again until the app is started anew, or the step is run by hand.
        """
        gave_up_measuring = () if all_candidates else self._gave_up[STEP_MEASURE]
        gave_up_grading = () if all_candidates else self._gave_up[STEP_GRADE]
        held = identity_drafts.held_ids(self.library, rows)
        held.update(activity.shared_images(self.library, rows) if shared is None else shared)
        pending = {}
        if all_candidates or self._price_retry.is_file():
            pricable = [r for r in rows if r["card_id"] not in held and r.get("card_code")
                        and r.get("price_product") != prices.BY_HAND and not miscut.held(r)]
            if pricable:
                pending[STEP_PRICE] = pricable
        photos = photo_groups(rows)
        candidates = {
            STEP_MEASURE: [row for row in rows if row.get("front_file") and not row.get("corners_seen")
                           and not protection.held(row) and not capture.pair_flagged(row)
                           and row.get("duplicate") != duplicates.RESCAN
                           and not is_stale(row) and not row.get("measurement_revision")
                           and row["card_id"] not in gave_up_measuring],
            STEP_READ: [row for row in rows if is_unread(row) and row["card_id"] not in held],
            STEP_GRADE: [row for row in rows if row["card_id"] not in photos and grader.batch_eligible(row)
                         and not grader.completed(row)
                         and row["card_id"] not in gave_up_grading],
        }
        if candidates[STEP_MEASURE]:
            paused = measurement_review.pending_checks(
                self.library, rows, {r["card_id"] for r in candidates[STEP_MEASURE]})
            candidates[STEP_MEASURE] = [r for r in candidates[STEP_MEASURE] if r["card_id"] not in paused]
        if holds is None:
            ids = {r["card_id"] for group in candidates.values() for r in group}
            holds = evidence_checks.holds(self.library, rows, ids, grading=True) if ids else {}
        return pending | {k: [r for r in group if r["card_id"] not in holds
                              or (k != STEP_GRADE and holds[r["card_id"]] in scan_backing.PROJECTION_HOLDS)]
                          for k, group in candidates.items()}

    def queue_state(self, rows: list[dict] | None = None, settings: dict | None = None,
                    *, waiting: dict | None = None) -> dict:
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
        if waiting is None:
            waiting = self.waiting(rows)
        counts = {step: len(cards) for step, cards in waiting.items()}
        cards = len({row["card_id"] for step_cards in waiting.values() for row in step_cards})
        blocked = []
        if counts.get(STEP_PRICE):
            blocked.append({"step": STEP_PRICE, "reason": "the local price guide needs another lookup"})
        # Polling /api/jobs only needs the services with work waiting for them.
        if not self.mac_reader_only and counts[STEP_READ] and self.reader_state()["reachable"] is False:
            blocked.append({"step": STEP_READ, "reason": "the card reader does not answer"})
        if not self.mac_reader_only and counts[STEP_GRADE] and self.grader_state()["reachable"] is False:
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
        return {"installed": capture.scanner_installed(), "scanners": capture.list_scanners()}

    def ping(self, auth_required: bool = False) -> dict:
        """Lightweight health/discovery payload used by the Mac and iOS apps."""
        _, rows = read_catalogue(self.library)
        resolved = self.library.resolve()
        return {
            "ok": True,
            "app": "card-grading",
            "version": 1,
            "mac_reader_only": self.mac_reader_only,
            "protected_cards": True,
            "protected_retries": True,
            "protected_routes_v1": True,
            "saved_scan_routes_v1": True,
            "feeder_routes_v1": True,
            "feeder_confirmation": True,
            "feeder_receipts": True,
            "reviewed_rescans": True,
            "rescan_positions_v1": True,
            "device_review_v1": True,
            "ff680w_pilot": card_driver.pilot_available(),
            "targeted_rescans": True,
            "guided_rescans": True,
            "library_name": resolved.name,
            "library_key": dashboard.source(self.library)["key"],
            "library": str(resolved),
            "host": socket.gethostname(),
            "cards": sum(1 for row in copy_positions.Inventory(self.library, rows).rows if duplicates.original(row)),
            "scanner": capture.scanner_installed(),
            "auth_required": auth_required,
        }

    def upload_cards(self, options: dict, *, scan_folder: bool = False) -> dict:
        """Import base64-encoded front/back card images from a browser or native app.

        With an ``upload_id`` (a name that the sender gave this upload), the upload is taken in
        once: when its cards are in the library already, the answer says so (``already_added``)
        and no job is started; when the job that takes it in is still running, the answer is
        that job. So an upload whose answer was lost can be sent again.
        """
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
        # Check before receipt lookup as well. A restored or replaced library can share a URL.
        if "library_key" in options and options["library_key"] != dashboard.source(self.library)["key"]:
            raise ApiError("The library changed. Reconnect to the original library before uploading.",
                           HTTPStatus.PRECONDITION_FAILED)
        receipt = capture.ImportSession(self.library, "scan-upload" if scan_folder else "photo-upload", activity=True)
        upload_id = options.get("upload_id", "")
        if not isinstance(upload_id, str) or (upload_id and not _UPLOAD_ID_RE.fullmatch(upload_id)):
            raise ApiError("upload_id: letters, digits, '-', '_' and '.', 100 at most")
        options = dict(options)
        raw_cards = options.get("cards")
        if not isinstance(raw_cards, list) or not raw_cards:
            raise ApiError("cards: provide at least one card image to upload")
        if len(raw_cards) > MAX_UPLOAD_CARDS:
            raise ApiError(f"cards: at most {MAX_UPLOAD_CARDS} cards per upload")

        pairing = capture_quality.scan_pairing(options, raw_cards) if scan_folder else ""
        if not scan_folder and "scan_pairing" in options:
            raise ApiError("Use the scan folder upload for scanner pages.")
        if scan_folder and bool(options.get("single_sided")) != (pairing == "fronts"):
            raise ApiError("Check the fronts-only setting for the selected scan folder.")

        protected = capture_quality.protected_import(options)
        for flag in ("preserve_sides", "single_sided", "second_look", "check_before_add"):
            if not isinstance(options.get(flag, False), bool):
                raise ApiError("Choose the upload settings again before adding these cards.")
        for field in ("rescan_target", "rescan_stamp", "rescan_code", "rescan_step"):
            if options.get(field) is not None and not isinstance(options[field], str):
                raise ApiError("Choose a valid original before uploading a rescan.")
        if options.get("rescan_step"):
            if len(raw_cards) != 1 or not isinstance(raw_cards[0], dict) or not raw_cards[0].get("back"):
                raise ApiError("Include both sides of the card for this session.")
            if not upload_id:
                # Give a moved-on guided session its useful recovery message before decoding.
                # A named retry may already have committed and must consult the receipt first.
                rescan_center.prepare(self.library, options)
        decoded: list[tuple[bytes, bytes | None]] = []
        for idx, item in enumerate(raw_cards, start=1):
            if not isinstance(item, dict):
                raise ApiError(f"card {idx}: expected an object with 'front' image")
            if "protected" in item:
                raise ApiError("Choose protection for the whole upload. Send protected cards separately.")
            front_bytes = capture_quality.decode_image(item.get("front"), f"card {idx} front", source=True)
            back_raw = item.get("back")
            back_bytes = capture_quality.decode_image(back_raw, f"card {idx} back", source=True) if back_raw else None
            decoded.append((front_bytes, back_bytes))

        single_sided = all(back is None for _, back in decoded)
        if options.get("single_sided") and not single_sided:
            raise ApiError("A fronts-only upload cannot include backs. Check both sides before sending.")

        replacements = [item.get("replacement", False) if scan_folder else False for item in raw_cards]
        request = _upload_digest(batch, options, decoded, pairing, replacements) if upload_id else None

        def work(job: Job) -> str:
            job.stoppable = True
            job.say(f"Importing {cards_of(len(decoded))} uploaded to {batch} ...")
            with tempfile.TemporaryDirectory() as temporary:
                folder = Path(temporary)
                pages = []
                for idx, (front_bytes, back_bytes) in enumerate(decoded, start=1):
                    front = folder / f"card_{idx:04d}.jpg"
                    receipt.save_upload(front, front_bytes)
                    back = None
                    if back_bytes is not None and not single_sided:
                        back = folder / f"card_{idx:04d}_b.jpg"
                        receipt.save_upload(back, back_bytes)
                    if scan_folder:
                        pages.append(capture.CardScan(front, back, pairing, replacements[idx - 1]))
                common = dict(upload_id=upload_id, rescan=rescan, stop_event=job.stop,
                              protected=protected, upload_sha256=request, receipt=receipt,
                              on_check=capture_quality.load_review(self, job, options),
                              on_progress=lambda done, total, _: self._cropping(job, done, total))
                if scan_folder:
                    rows = capture.import_cards(pages, self.library, batch, **common,
                                                odd_pages=pairing == "alternating" and pages[-1].back is None,
                                                by_order=pairing == "alternating")
                else:
                    rows = capture.import_folder(folder, self.library, batch, single_sided=single_sided, **common,
                                                 preserve_sides=options.get("preserve_sides") is True, photo=True)
            if not rows and not upload_id:
                with self.lock:
                    receipt.acknowledge()
                return capture.ALREADY_ADDED
            if upload_id and not rows:
                with self.lock:
                    receipt.check()
                    if catalogue.upload_receipt(self.library, upload_id):
                        return "Already added"
            if upload_id and rows:
                # Keep the bounded legacy history for older clients. SQLite is authoritative.
                with self.lock:
                    receipt.check()
                    try:
                        remember_upload(self.library, upload_id, rows[0]["batch"], len(rows), request)
                    except OSError as error:
                        job.say(f"Upload committed. Could not update legacy upload history ({error}).")
            summary = self._added(job, rows)
            with self.lock:
                receipt.acknowledge()
            return summary

        # Check and reserve together, after decoding and before the worker can touch any files.
        # Do not revalidate today's target for a committed upload. Its session may have ended.
        with self.lock:
            try:
                receipt.check()
            except capture.CaptureError as error:
                raise ApiError(str(error), HTTPStatus.PRECONDITION_FAILED) from error
            running = self.running(SCAN_LANE)
            if upload_id:
                try:
                    capture.recover_import(self.library)
                    catalogue.refresh_mirror(self.library)
                except capture.CaptureError as error:
                    raise ApiError(str(error), HTTPStatus.CONFLICT) from error
                earlier = catalogue.upload_receipt(self.library, upload_id) or next(
                    (upload for upload in known_uploads(self.library) if upload["id"] == upload_id), None)
                intent = catalogue.upload_intent(self.library, upload_id)
                bound = intent[0] if intent else (earlier or {}).get("request_sha256")
                if bound is not None and bound != request:
                    raise ApiError("This upload ID belongs to different images or settings. "
                                   "Check the original upload and retry it unchanged.", HTTPStatus.PRECONDITION_FAILED)
                if earlier is not None:
                    # A legacy receipt proves only that something arrived. Even a matching
                    # batch and count must not cause the sender to drop a different draft.
                    if bound is None:
                        raise ApiError("This older receipt cannot confirm the images. Check the saved cards "
                                       "against the original upload before adding anything again.",
                                       HTTPStatus.PRECONDITION_FAILED)
                    try:
                        capture.check_upload(self.library, earlier, read_catalogue(self.library)[1])
                    except capture.CaptureError as error:
                        raise ApiError(str(error), HTTPStatus.CONFLICT) from error
                    number = earlier.get("cards")
                    return {"already_added": True, "card_ids": earlier.get("card_ids", []),
                            "upload_id": upload_id, "batch": earlier.get("batch") or "",
                            "cards": number if isinstance(number, int) else 0,
                            "added_at": earlier.get("added_at") or "",
                            "message": "already added" + (f": {cards_of(number)}" if isinstance(number, int) else "")
                                       + (f" went into {earlier['batch']}" if earlier.get("batch") else "")
                                       + (f" at {earlier['added_at']}" if earlier.get("added_at") else "")}
                if running and running.upload_id == upload_id:
                    return running.as_dict()
            if running:
                raise ApiError(f"'{running.name}' is still running", HTTPStatus.CONFLICT)

            rescan = rescan_center.prepare(self.library, options)
            if rescan and rescan.get("rescan_target") and len(decoded) != 1:
                raise ApiError("Upload only the selected card for a prepared rescan.")
            if rescan and rescan.get("rescan_step") and decoded[0][1] is None:
                raise ApiError("Include both sides of the card for this session.")
            if upload_id:
                if intent is None:
                    catalogue.reserve_upload(self.library, upload_id, request, rescan)
                elif intent[1] != rescan:
                    # Older senders can omit the stamp and code. Preserve what the server first resolved.
                    raise ApiError("The selected original changed. Check the saved photos and select the card again.",
                                   HTTPStatus.PRECONDITION_FAILED)
            return self.start(f"Upload into {batch}", work, writes_catalogue=False, upload_id=upload_id,
                              lane=SCAN_LANE, kind="upload")

    def _require_idle_writer(self) -> None:
        for lane in LANES:
            job = self.running(lane)
            if job is not None and job.writes_catalogue:
                raise ApiError(f"Wait until '{job.name}' has finished: it is working on the catalogue",
                               HTTPStatus.CONFLICT)

    def _check_sets(self, batch: str | None = None) -> int:
        """Keep cross-box matches visible without writing to cards outside the selection."""
        return sets.check_library(self.library, lock=self.lock, batch=batch, extra_columns=APP_COLUMNS)


    def change_settings(self, options: dict) -> dict:
        with self.lock:
            before = self.settings()
            if self.mac_reader_only:
                # A form may include the displayed blank endpoints or disabled switch.
                # Never save those session overrides into the collector's usual settings.
                fixed = {READER_URL, READER_MODEL, GRADER_URL, "auto"}
                for key in fixed.intersection(options):
                    if options[key] != before[key] or type(options[key]) is not type(before[key]):
                        self.require_external_services()
                options = {k: v for k, v in options.items() if k not in fixed}
                if options:
                    save_settings(self.library, options, self.url, self.grader_url)
                return self.settings()
            settings = save_settings(self.library, options, self.url, self.grader_url)
        # set to go on by itself, or given another model server: the cards that wait are tried now
        if settings["auto"] and any(settings[name] != before[name] for name in ("auto", READER_URL, READER_MODEL,
                                                                               GRADER_URL)):
            self._retry_pause = PIPELINE_RETRY_SECONDS or 0.0
            if PIPELINE_RETRY_SECONDS is not None:
                self._try_again_in(0)
        return settings



if __name__ == "__main__":
    main()
