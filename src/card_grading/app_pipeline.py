"""Two-lane job orchestration, automatic background queue, and tool pipelines for CardApp."""

from __future__ import annotations

import copy
import hashlib
import threading
import time
import traceback
import urllib.parse
import uuid
from functools import partial
from http import HTTPStatus
from pathlib import Path

from card_grading import (
    activity,
    backup,
    calibration,
    capture,
    capture_quality,
    card_driver,
    catalogue,
    dashboard,
    duplicates,
    evidence_checks,
    grader,
    identify,
    identity_drafts,
    measurement_review,
    miscut,
    pricedb,
    prices,
    protection,
    recovery_inventory,
    recovery_reservations,
    recovery_transfer,
    rescan_center,
    scan_backing,
    scanner_evidence,
    scanner_guard,
    sets,
    strict_jpeg,
)
from card_grading.app_cards import (
    KEPT_APART_COLUMN,
    MEASURE_COLUMNS,
    cards_of,
    fix_sides,
    for_review,
    is_stale,
    is_unread,
    load_places,
    measure_centering,
    photo_groups,
    set_aside,
)
from card_grading.app_settings import (
    GRADE_MAX_FAILED_IN_A_ROW,
    GRADE_SAVE_EVERY,
    GRADER_URL,
    LANES,
    MEASURE_JOB,
    PIPELINE_JOB,
    PIPELINE_RETRY_MAX_SECONDS,
    PIPELINE_RETRY_SECONDS,
    PIPELINE_START_SECONDS,
    READER_MODEL,
    READER_URL,
    SCAN_LANE,
    STEP_GRADE,
    STEP_MEASURE,
    STEP_PRICE,
    STEP_READ,
    WORK_LANE,
    ApiError,
    Job,
    _app_attr,
    _check_batch,
    list_failed_scans,
    notify,
    read_catalogue,
    write_catalogue,
)


class PipelineMixin:
    """Mixin providing two-lane jobs, automatic queue progression, and batch tools for ``CardApp``."""

    def start(self, name: str, work, writes_catalogue: bool = True, upload_id: str = "",
              lane: str = WORK_LANE, kind: str = "tool", automatic: bool = False, request_id: str = "",
              *, recovery_id: str = "", stoppable: bool = False) -> dict:
        """Run ``work(job)`` in the background, in a lane. It returns the message that is shown when it is done.

        One job runs in a lane at a time: a scan does not wait for the cards of the last one to be
        read, and the other way round.
        """
        with self.lock:
            running = self.running(lane)
            if running is not None:
                raise ApiError(f"'{running.name}' is still running", HTTPStatus.CONFLICT)
            if lane == WORK_LANE and not request_id:
                # Job numbers can repeat after a restart. Preserve caller receipts (e.g. Mac reads).
                request_id = "work:" + uuid.uuid4().hex
            job = Job(name, writes_catalogue, upload_id, lane, kind, automatic, request_id, recovery_id=recovery_id)
            # An immediate Stop must work before the worker gets its first time slice.
            job.stoppable = stoppable or (lane == SCAN_LANE and kind in ("scan", "calibration"))
            self.jobs[lane] = job

        def run() -> None:
            try:
                job.ended("done", work(job) or "Done")
            except capture.ReviewStopped as stopped:
                job.cancelled = True
                job.at("stopped")
                job.ended("done", str(stopped))
            except (capture.CaptureError, identify.IdentifyError, prices.PriceError, pricedb.PriceDbError,
                    backup.BackupError, sets.SetError, grader.GraderError, catalogue.CatalogueError,
                    ApiError) as error:
                job.ended("failed", str(error))
            except Exception as error:   # shown in the app instead of ending the thread silently
                job.say(traceback.format_exc())
                job.ended("failed", f"{type(error).__name__}: {error}")
            if lane == WORK_LANE:
                self._wake.set()   # the lane is free: cards that came in meanwhile are worked through now

        try:
            threading.Thread(target=run, daemon=True).start()
        except RuntimeError as error:
            job.ended("failed", f"Could not start {name}. {error}")
        return job.as_dict()

    def cancel(self, lane: str = "", *, displayed: dict | None = None) -> dict:
        """Stop the job that is running in a lane; without one, whatever is running (a scan before the rest)."""
        if lane and lane not in LANES:
            raise ApiError("lane: scan or work")
        job = self.running(lane) if lane else (self.running(SCAN_LANE) or self.running(WORK_LANE))
        if not job or job.state != "running" or not (job.process is not None or job.stoppable):
            raise ApiError("Nothing is running that can be stopped")
        # A stale tab may still show the same job number after restarting this library.
        # Only in-process cancellation has no displayed payload. Even an empty POST is a payload.
        if displayed is not None and job.lane == WORK_LANE and job.request_id:
            # Legacy Stop targets the current lane without naming a job. A Stop
            # naming a particular job must always identify the same run.
            specific = job.kind in ("identities", "preview") or "number" in displayed or "request_id" in displayed
            if specific and (lane != WORK_LANE or "request_id" not in displayed or "number" not in displayed):
                raise ApiError("This job changed. Check Jobs before stopping it.", HTTPStatus.CONFLICT)
        if displayed and (displayed.get("request_id", job.request_id) != job.request_id
                          or type(displayed.get("number", job.number)) is not int
                          or displayed.get("number", job.number) != job.number):
            raise ApiError("This job changed. Check Jobs before stopping it.", HTTPStatus.CONFLICT)
        job.cancelled = True
        job.interrupt()
        return job.as_dict()

    def _added(self, job: Job, rows: list[dict]) -> str:
        """Say what was added, and have the new cards measured, read and priced behind the scenes.

        That is no part of the scan: the scanner is free for the next stack as soon as the cards
        of this one are in the library (see ``_work_through``).

        The persisted second-look flag says that the cards are in the library already and went through once more,
        the other way round: they are joined to their first scans once they are read (see
        ``rescan_center.join``).
        """
        if not rows:
            raise ApiError("No cards were scanned")
        batch = rows[0]["batch"]   # as the library spells it, which may not be how it was typed
        job.card_ids = [row["card_id"] for row in rows]
        to_review = sum(row["status"] == capture.STATUS_REVIEW for row in rows)
        fronts_only = sum(row.get("note") == "no back image" for row in rows)
        look_alikes = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
        cut_off = sum(capture.is_cut_off(row) for row in rows)
        with self._pipeline_lock:
            self._new_cards |= {row["card_id"]: batch for row in rows}
        self._go_on()
        # The receipt and collection count originals only. A pending match is still a rescan.
        added = sum(map(duplicates.original, rows))
        summary = [f"{cards_of(added)} added to {batch}"] if added else []
        if rescans := len(rows) - added:
            label = "1 rescan" if rescans == 1 else f"{rescans} rescans"
            summary.append(f"{label} saved for {batch}")
            if not added:
                summary.append("No new cards")
        if count := sum(map(protection.held, rows)):
            summary.append(f"{count} protected · received images saved, automatic grading paused")
        if fronts_only:
            summary.append(f"{fronts_only} front only")
        if to_review > fronts_only:
            summary.append(f"{to_review - fronts_only} to review")
        if cut_off:
            summary.append(f"{cut_off} with a possibly cropped edge")
        if look_alikes:
            summary.append(f"{look_alikes} possible duplicate{'s' if look_alikes != 1 else ''}")
        # Native clients split the headline and the additional information at semicolons.
        return "; ".join(summary)

    # ---- the cards that wait: measured, read, priced and graded behind the scenes

    # An outstanding local lookup gets a fresh attempt each time the library opens.
    _allow_price_retry = True

    def watch(self) -> None:
        """Have the cards that wait worked through by themselves from here on (see ``_watch``)."""
        if self._watcher is None:
            start_delay = _app_attr("PIPELINE_START_SECONDS", PIPELINE_START_SECONDS)
            if start_delay is not None:   # what was left waiting when the app was stopped
                self._try_again_in(start_delay)
            self._watcher = threading.Thread(target=self._watch, daemon=True)
            self._watcher.start()

    def close(self) -> None:
        """End what ``watch`` started, and what runs: a scanner would go on feeding with nobody to take its cards."""
        self._closed.set()
        self._wake.set()
        for job in filter(None, map(self.running, LANES)):
            job.interrupt()

    def _watch(self) -> None:
        """Start a go at the cards that wait whenever there is reason to: see ``_go_on``."""
        while not self._closed.is_set():
            with self._pipeline_lock:
                pause = None if self._retry_at is None else max(0.0, self._retry_at - time.monotonic())
            # (nothing is started while the lane is taken: its job wakes this when it ends)
            self._wake.wait(None if self.running(WORK_LANE) is not None else pause)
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
            self._retry_pause = _app_attr('PIPELINE_RETRY_SECONDS', PIPELINE_RETRY_SECONDS) or 0.0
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
            if not (waiting[STEP_MEASURE] or (waiting.get(STEP_PRICE) and self._allow_price_retry)
                    or (waiting[STEP_READ] and self.reader_state(refresh=True)["reachable"])
                    or (waiting[STEP_GRADE] and self.grader_state(refresh=True)["reachable"])):
                self._try_again_in(self._retry_pause if waiting[STEP_READ] or waiting[STEP_GRADE] else None)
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
        retry_delay = _app_attr("PIPELINE_RETRY_SECONDS", PIPELINE_RETRY_SECONDS)
        # A broken guide gets one timed retry. Keep the request on disk for a restart,
        # another stack or Prices, without scheduling the same failed lookup forever.
        self._allow_price_retry = not (before.get(STEP_PRICE) and left.get(STEP_PRICE) and not new)
        if job.stop.is_set():
            self._retry_pause = retry_delay or 0.0
        elif auto and retry_delay is not None and (left[STEP_READ] or left[STEP_GRADE]
                                                   or (left.get(STEP_PRICE) and self._allow_price_retry)):
            # cards still wait for a model server: tried again by themselves, at longer and longer
            # pauses while nothing comes of it
            got_on = any(left[step] < before.get(step, 0) for step in left)
            self._retry_pause = (retry_delay if got_on
                                 else min(PIPELINE_RETRY_MAX_SECONDS, max(self._retry_pause, 1.0) * 2))
            self._try_again_in(self._retry_pause)
        else:
            self._retry_pause = retry_delay or 0.0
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
        sources = measurement_review.initial_sources(self.library, rows, {r["card_id"] for r in todo})
        done_count = 0

        def on_progress(index: int, total: int) -> None:
            nonlocal done_count
            done_count = index
            job.at(STEP_MEASURE, index, total)

        measure_centering(self.library, todo, rows, stop=job.stop.is_set, on_progress=on_progress)
        processed = todo[:done_count]
        results = {row["card_id"]: {column: row.get(column, "") for column in MEASURE_COLUMNS} for row in processed}
        with self.lock:
            columns, rows = read_catalogue(self.library)
            current = measurement_review.initial_sources(self.library, rows, set(results))
            valid = {cid for cid in current if current[cid] == sources.get(cid)}
            valid.difference_update(evidence_checks.holds(self.library, rows, valid))
            valid.difference_update(measurement_review.pending_checks(self.library, rows, valid, cached=False))
            # An edit, a linked scan or a review may have finished while the images were being measured.
            if not valid:
                return 0
            for row in rows:
                if row["card_id"] in valid:
                    grader.bind_legacy_estimate(row)
                    row.update(results[row["card_id"]])
            self._gave_up[STEP_MEASURE] |= {cid for cid in valid if not results[cid].get("corners_seen")}
            write_catalogue(self.library, columns, rows)
        return len(valid)

    def _grade_cards(self, job: Job, todo: list[dict], state: dict, give_way=lambda: False) -> tuple[int, list[str]]:
        """Have the AI grader grade cards, and save the grades as they come. Returns how many, and what failed.

        The grades are added to the catalogue as it is by then, a few cards at a time: a run that
        ends early keeps what it graded. A grader that fails card after card is not sent the rest.
        ``give_way`` is asked before every card whether to leave the rest for later.
        """
        total, graded, in_a_row = len(todo), 0, 0
        # Rotating an image or swapping sides can replace a file without changing its name.
        revisions = {row["card_id"]: grader.grade_revision(self.library, row) for row in todo}
        pending: dict[str, dict] = {}
        problems: list[str] = []
        snapshot_revision, snapshot = None, []

        def excluded(rows: list[dict], keys: set[str]) -> set[str]:
            # An unlinked capture can restore a disputed partner or a protected
            # original. Restrict the detailed checks, never the set of possible donors.
            return photo_groups(rows) | evidence_checks.holds(self.library, rows, keys, grading=True).keys()

        def still_current(key: str, row: dict | None, held: set[str]) -> bool:
            return bool(row and key not in held and grader.batch_eligible(row)
                        and revisions[key][2] and grader.grade_revision(self.library, row) == revisions[key])

        def save() -> None:
            nonlocal graded
            if not pending:
                return
            with self.lock:
                columns, rows = read_catalogue(self.library)
                current = {row["card_id"]: row for row in rows}
                same_grader = self.settings()[GRADER_URL] == state["url"]
                held = excluded(rows, set(pending)) if same_grader else set(pending)
                accepted = 0
                for key, result in pending.items():
                    row = current.get(key)
                    if not still_current(key, row, held):
                        problems.append(f"{key}: card, review status or grader changed, discarded stale grade")
                        continue
                    grader.apply_grade_to_row(row, result, media=revisions[key][2])
                    accepted += 1
                if accepted:
                    write_catalogue(self.library, columns, rows)
                graded += accepted
                pending.clear()

        job.at(STEP_GRADE, 0, total)
        try:
            for index, key in enumerate(revisions, start=1):
                if job.stop.is_set() or give_way():
                    break
                # Cache catalogue rows only. Recheck files and review holds before
                # each dispatch even if no catalogue edit occurred during prediction.
                with self.lock:
                    if self.settings()[GRADER_URL] != state["url"]:
                        problems.append("The grader changed. Further requests were stopped.")
                        break
                    current = catalogue.get_card(self.library, key)
                    latest = catalogue.revision(self.library)
                    if not latest or latest != snapshot_revision:
                        snapshot = read_catalogue(self.library)[1]
                        snapshot_revision = latest
                    if not still_current(key, current, excluded(snapshot, {key})):
                        problems.append(f"{key}: card or review status changed, skipped before grading")
                        job.at(STEP_GRADE, index, total)
                        continue
                    front = self.library / current["front_file"]
                    back = self.library / current["back_file"]
                try:
                    result = grader.grade_for_model(front, back, state)
                    pending[key] = result
                    in_a_row = 0
                except grader.ScanPreparationError as error:
                    # A damaged file is a local failure. Leave it for a manual retry and
                    # keep processing the other cards even after several bad scans.
                    problems.append(f"{key}: {error}")
                    self._gave_up[STEP_GRADE].add(key)
                except grader.GraderError as error:
                    problems.append(f"{key}: {error}")
                    in_a_row += 1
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
        graded, problems = self._grade_cards(job, todo, state, give_way=lambda: bool(self._new_cards))
        for problem in problems[-5:]:
            job.say(problem)
        if problems:
            self.grader_state(refresh=True)   # so that the page says how the grader stands now
        return [f"{graded} AI graded"] if graded else []

    @staticmethod
    def _confirmed_request(options: dict) -> str:
        key = options.get("request_id")
        if (options.get("loose_confirmed") is not True or options.get("protected", False) is not False
                or not isinstance(key, str) or not key):
            raise ApiError("Confirm a fresh load of suitable loose paper cards in the updated app. No feed started.")
        return key

    def _reserve_feed(self, options: dict, kind: str) -> Path:
        """Reserve before discovery. Once the result is uncertain only saved files can be retried."""
        key = self._confirmed_request(options)
        self.library.mkdir(parents=True, exist_ok=True)
        self._check_destination(options)
        receipt = {k: options[k] for k in ("library_key", "batch", "device", "resolution", "pilot_cards", "card_count",
                                           "profile", "edge", "rescan_target", "rescan_step", "single_sided",
                                           "second_look", "rescan_revision", "closer_ids", "feeder_revision",
                                           "full_area", "flip", "flipped", "feed", "loose_confirmed") if k in options}
        try:
            return scanner_evidence.reserve_request(self.library, key, {"kind": kind, **receipt})
        except capture.CaptureError:
            # A shutdown or pending adjustment takes precedence over a replay warning.
            self._check_feed()
            raise

    def _check_destination(self, options: dict) -> None:
        key = dashboard.source(self.library)["key"]
        if options.get("library_key", key) != key:
            raise ApiError("The library changed. Check the destination before feeding.",
                           HTTPStatus.PRECONDITION_FAILED)
        options["library_key"] = key

    def _check_feed(self, job: Job | None = None) -> None:
        if self._closed.is_set() or job and job.stop.is_set():
            raise ApiError("Stopped before starting the feeder.")
        capture.check_recovery(self.library)

    def _feed_revision(self) -> str:
        last = self.jobs[SCAN_LANE]
        mark = scanner_guard.last_pass()
        if mark in ("busy", "unavailable") or last and last.state == "running":
            return ""
        source = (self._feed_session, last.number if last else 0, mark, dashboard.source(self.library)["key"])
        return hashlib.sha256(repr(source).encode()).hexdigest()[:32]

    def _feed_mark(self) -> tuple[Job | None, bool, str]:
        # Snapshot before validation. A busy job might end or be replaced while a request is being checked.
        previous = self.jobs[SCAN_LANE]
        busy = previous is not None and previous.state == "running"
        return previous, busy, "busy" if busy else scanner_guard.last_pass()

    def _start_feed(self, mark: tuple[Job | None, bool, str], name: str, work, kind: str,
                    options: dict) -> dict:
        previous, was_busy, last_pass = mark
        with self.lock:
            # start() publishes the job under the same reentrant lock. Never queue a stale confirmation.
            if (was_busy or self.jobs[SCAN_LANE] is not previous or scanner_guard.last_pass() != last_pass
                    or "feeder_revision" in options and (not options["feeder_revision"]
                                                          or options["feeder_revision"] != self._feed_revision())):
                raise ApiError("The scanner was busy or the scan job changed. Check Jobs and saved pages first.",
                               HTTPStatus.CONFLICT)
            self._check_destination(options)
            return self.start(name, work, writes_catalogue=False, lane=SCAN_LANE, kind=kind,
                              request_id=options["request_id"])

    def scan(self, options: dict, *, pilot: bool = False) -> dict:
        mark = self._feed_mark()
        # The worker keeps this exact reviewed request even if a caller reuses its form.
        options = copy.deepcopy(options)
        if options.get("protected"):
            raise ApiError("Use Photos or Import folder to add images of protected cards.")
        if any(k in options for k in ("card_count", "calibration_cards", "one_card", "source", "mode",
                                     "capture_options", "driver_crop", "card_mode", "card_speed", "extra_options",
                                     "scan_area_mm", "profile", "calibration", "feed", "flipped", "edge")):
            raise ApiError("The selected scanner action does not support these settings. No feed started.")
        if (any(type(options.get(k, False)) is not bool for k in
                ("single_sided", "second_look", "full_area", "flip", "check_before_add"))
                or any(not isinstance(options.get(k, ""), str) for k in
                       ("device", "rescan_target", "rescan_stamp", "rescan_code", "rescan_step", "rescan_revision"))
                or type(options.get("resolution", capture.DEFAULT_RESOLUTION)) is not int):
            raise ApiError("Check the scanner, resolution and load settings again. No feed started.")
        count = options.get("pilot_cards", 0)
        if pilot:
            if (type(count) is not int or count not in card_driver.PILOT_COUNTS
                    or options.get("loose_confirmed") is not True or not options.get("request_id")
                    or not card_driver.selected_device(options.get("device"))
                    or options.get("resolution") != 600 or options.get("single_sided") is not False
                    or options.get("full_area") is not False or (options.get("second_look") and count != 1)):
                raise ApiError("Confirm a fresh load of 1, 3, 4, 5 or 10 loose cards and select the Epson. "
                               "The pilot uses 600 dpi duplex. A rescan takes one card.")
            if not card_driver.pilot_available():
                raise ApiError("Build the current FF-680W driver with verified duplex headers on the library "
                               "computer and check its exports with nm. No feed started.")
            try:
                strict_jpeg.decoder()
            except strict_jpeg.Unavailable as exc:
                raise ApiError(f"{exc} No feed started.", HTTPStatus.CONFLICT) from exc
        elif "pilot_cards" in options:
            raise ApiError("Use the dedicated FF-680W pilot action. No feed started.")
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)

        # Older targeted requests still identify one specific card. Pin its current revision
        # on arrival. A general second look must supply the revision the operator saw.
        reviewed = options.get("rescan_revision")
        if options.get("second_look") and options.get("rescan_target") and "rescan_revision" not in options:
            reviewed = self.library_revision()

        def selection():
            settings = self.settings()
            if "closer_ids" in options:
                rescan_center.check_closer(self.library, options, settings)
            prepared = rescan_center.prepare(self.library, options | {"batch": batch}, feeder_settings=settings)
            # Evidence checks can take time. Catch changes committed while the files were being checked.
            if prepared and reviewed != self.library_revision():
                raise ApiError("The library changed or this second look is missing its review. "
                               "Review the cards again before feeding.", HTTPStatus.PRECONDITION_FAILED)
            return prepared

        rescan = selection()
        resolution = options.get("resolution", capture.DEFAULT_RESOLUTION)
        if not 1 <= resolution <= capture.MAX_FEEDER_RESOLUTION:
            raise ApiError(f"resolution: from 1 to {capture.MAX_FEEDER_RESOLUTION} dpi")
        chosen_device = str(options.get("device") or "").strip() or None
        if not (pilot or (rescan and rescan.get("rescan_target"))):
            try:
                capture.check_scanimage_output(self.library, chosen_device)
            except capture.CaptureError as error:
                raise ApiError(str(error)) from error
        scan_area = None if options.get("full_area") else capture.DEFAULT_SCAN_AREA_MM
        sides = 1 if options.get("single_sided") else 2
        reservation = self._reserve_feed(options, "ff680w" if pilot else "scan")
        receipt = capture.ImportSession(self.library, "feeder", activity=True)

        @capture.scanner_session()
        def work(job: Job) -> str:
            def check_selection():
                self._check_destination(options)
                receipt.check()
                if rescan and selection() != rescan:
                    raise ApiError("The selected copy changed. Check it before confirming a new pass.")
                self._check_feed(job)

            check_selection()
            scanner_guard.begin_pass(mark[2])
            if pilot:
                device = self._calibration_device(chosen_device)
            elif chosen_device:
                if sum(s["device"] == chosen_device for s in capture.list_scanners()) != 1:
                    raise ApiError("The selected scanner is unavailable or ambiguous. Refresh the device list.")
                device = chosen_device
            else:
                # Without the card scanner, scanimage would take whatever scanner it finds first (a printer
                # on the network, say): better to say that the card scanner is not there
                job.say("Looking for the card scanner ...")
                device = capture.find_scanner()
                if device is None:
                    raise ApiError("The card scanner was not found. No feed started. Check Wi-Fi or USB "
                                   "and review saved scans. A new pass needs fresh confirmation.")
            check_selection()
            job.at("scan", 0, count)
            job.say(f"Scanning the feeder at {resolution} dpi"
                    + (" (full area)" if scan_area is None else "") + " ...")
            rows = capture.scan_into_library(
                self.library, batch, resolution, device, flip=bool(options.get("flip")),
                operator_confirmed=True, pilot_cards=count, request_id=options["request_id"], reservation=reservation,
                before_feed=check_selection, receipt=receipt,
                single_sided=bool(options.get("single_sided")), scan_area_mm=scan_area,
                on_process=lambda proc: setattr(job, "process", proc),
                stop_event=job.stop, rescan=rescan, on_check=capture_quality.load_review(self, job, options),
                on_saved=lambda name: setattr(job, "saved_scan", name),
                on_progress=lambda done, total, _: self._cropping(job, done, total),
                # how many cards have left the feeder so far (how many there are in it is not known)
                on_pages=lambda pages: job.at("scan", (pages + sides - 1) // sides, count))
            return self._added(job, rows)
        return self._start_feed(mark, f"Scan into {batch}", work, "scan", options)

    @staticmethod
    def _calibration_device(selected: str) -> str:
        devices = [s["device"] for s in capture.list_scanners()
                   if s["preferred"] and (not selected or s["device"] == selected)]
        if not devices:
            raise ApiError("No matching scanner. Check power and Wi-Fi or USB, then refresh the scanner list.")
        if len(devices) > 1:
            raise ApiError("Select a scanner before starting calibration")
        return devices[0]

    def inspect_scanner(self, options: dict) -> dict:
        """Only a listed Epson endpoint is accepted. No scan options or maintenance commands."""
        selected = options.get("device")
        if set(options) != {"device"} or not card_driver.selected_device(selected):
            raise ApiError("Select a single Epson USB or Wi-Fi scanner to check")
        if not card_driver.PLUGIN.is_file():
            raise ApiError("Build the private FF-680W card driver before checking the scanner")

        @capture.scanner_session()
        def work(job: Job) -> str:
            job.say("Reading scanner capabilities and start positions. No card is needed.")
            report = calibration.inspect_hardware(self.library, self._calibration_device(selected))
            if report["warning"]:
                job.went_wrong(report["warning"])
            return "Scanner check saved. No card was fed and no scanner settings were changed."

        return self.start("Check scanner", work, writes_catalogue=False, lane=SCAN_LANE, kind="inspection")

    def calibrate(self, options: dict) -> dict:
        """Use the scanner lane without scheduling any library or grading work."""
        mark = self._feed_mark()
        options = copy.deepcopy(options)
        if any(k in options for k in ("pilot_cards", "calibration_cards", "one_card", "source", "mode",
                                     "single_sided", "resolution", "second_look", "rescan_target", "full_area",
                                     "card_mode", "card_speed", "scan_area_mm", "extra_options", "driver_crop")):
            raise ApiError("Use only calibration settings for this action. No feed started.")
        profile, edge = str(options.get("profile", "")), str(options.get("edge", ""))
        session = str(options.get("session", "new"))
        selected = str(options.get("device") or "")
        count, feed = options.get("card_count", 1), options.get("feed", "long")
        flipped = options.get("flipped", False)
        if not calibration.valid_setup(count, feed, flipped):
            raise ApiError("Choose one or ten cards and a long or short edge first")
        if count == 10 and not card_driver.selected_device(selected):
            raise ApiError("Select an Epson scanner for ten-card calibration")
        if not calibration.available(profile) or edge not in calibration.EDGES:
            raise ApiError("Choose a calibration setting and feed edge A or B")
        try:
            card_options = card_driver.Options.from_request(options)
        except ValueError as error:
            raise ApiError(str(error)) from error
        if card_options and profile not in calibration.CARD_MODES:
            raise ApiError("Choose the FF-680W card driver to test capture options")
        if session != "new" and not calibration.ID.fullmatch(session):
            raise ApiError("Invalid calibration session")
        self._reserve_feed(options, "calibration")

        @capture.scanner_session()
        def work(job: Job) -> str:
            def check_destination():
                self._check_feed(job)
                self._check_destination(options)

            check_destination()
            scanner_guard.begin_pass(mark[2])
            job.say("Looking for the scanner…")
            device = self._calibration_device(selected)
            check_destination()
            job.at("scan", 0, count)
            report = calibration.scan_pass(
                self.library, session, profile, edge, device, card_count=count, feed=feed, flipped=flipped,
                card_options=card_options, operator_confirmed=True, before_feed=check_destination,
                request_id=options["request_id"],
                on_process=lambda proc: setattr(job, "process", proc), stop_event=job.stop,
                on_progress=job.at)
            if report["issues"]:
                job.went_wrong(" ".join(report["issues"]))
            return (f"Calibration saved for {cards_of(count)}, {feed} edge {edge} first. "
                    f"All {count * 2} original pages are under Scanner calibration.")

        return self._start_feed(mark, "Calibrate scanner", work, "calibration", options)

    def import_folder(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip()
        _check_batch(batch)
        protected = capture_quality.protected_import(options)
        rescan = rescan_center.prepare(self.library, options | {"batch": batch})
        folder = Path(str(options.get("folder") or "")).expanduser()
        if not str(options.get("folder") or "").strip() or not folder.is_dir():
            raise ApiError(f"Not a folder: {folder}")
        if "library_key" in options and options["library_key"] != dashboard.source(self.library)["key"]:
            raise ApiError("The library changed. Reconnect before importing.", HTTPStatus.PRECONDITION_FAILED)
        receipt = capture.ImportSession(self.library, "folder", folder, activity=True)

        def work(job: Job) -> str:
            job.stoppable = True
            job.say(f"Importing the scans in {folder} ...")
            rows = capture.import_folder(
                folder, self.library, batch, bool(options.get("single_sided")),
                protected=protected, receipt=receipt,
                stop_event=job.stop, rescan=rescan, on_check=capture_quality.load_review(self, job, options),
                on_progress=lambda done, total, _: self._cropping(job, done, total))
            summary = self._added(job, rows) if rows else capture.ALREADY_ADDED
            with self.lock:
                receipt.acknowledge()
            return summary
        return self.start(f"Import into {batch}", work, writes_catalogue=False, lane=SCAN_LANE, kind="import")

    def _failed_scan_folder(self, name: str, revision: str = "") -> tuple[Path, dict, str]:
        cleaned = str(name or "").strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in (".", ".."):
            raise ApiError("Invalid saved scan folder name")
        root = self.library.resolve() / capture.FAILED_SCANS_DIR
        if root.is_symlink() or (root / cleaned).is_symlink():
            raise ApiError("Select the original saved scan folder. Links cannot be retried or discarded.")
        folder = (root / cleaned).resolve()
        if not folder.is_relative_to(root) or folder == root or not folder.is_dir():
            raise ApiError(f"Saved scan folder not found: {cleaned}", HTTPStatus.NOT_FOUND)
        if not capture.is_saved_scan(folder):
            raise ApiError(f"{cleaned} is still being scanned", HTTPStatus.CONFLICT)
        try:
            meta = capture._load_failed_meta(self.library, folder)
            inventory = capture.scanner_evidence.saved_inventory(self.library, folder, meta)
            pages, incomplete, unassigned, missing = inventory
            if not pages or incomplete or unassigned or missing:
                raise capture.CaptureError("Transfer interrupted. Keep all saved pages and fragments for review.")
            current = capture.scanner_evidence.saved_revision(self.library, folder, meta)
        except (capture.CaptureError, OSError, ValueError) as exc:
            raise ApiError(f"Check the saved pages and receipt. {exc}", HTTPStatus.CONFLICT) from exc
        if revision != "" and revision != current:
            raise ApiError("The saved scan changed. Review the current pages before continuing.", HTTPStatus.CONFLICT)
        return folder, meta, current

    def inspect_failed_scan(self, options: dict) -> dict:
        """Account for an interrupted pilot on disk without reserving the feeder or importing pages."""
        inspect = partial(recovery_inventory.inspect_saved_pilot, _preflight=recovery_reservations.preflight)
        return self._read_failed_scan(options, inspect)

    def compare_failed_scan(self, options: dict) -> dict:
        """Show just the intact pairs with a decision bound to this library and its entire saved load."""
        if set(options) != {"name", "load_id", "library_key"}:
            raise ApiError("Choose the original saved load to compare its pairs.")
        return self._read_failed_scan(options, recovery_transfer.compare)

    def _read_failed_scan(self, options: dict, inspect) -> dict:
        name, load_id = options.get("name"), options.get("load_id")
        if not isinstance(name, str) or not name or not isinstance(load_id, str) or not load_id:
            raise ApiError("Choose an interrupted load to check its saved positions.")

        def check_source(expected):
            if self.running(SCAN_LANE):
                raise ApiError("Wait for the scan or import to finish before checking positions.", HTTPStatus.CONFLICT)
            if (dashboard.source(self.library)["key"] != expected or options.get("library_key", expected) != expected):
                raise ApiError("The library changed. Reopen the saved load.", HTTPStatus.CONFLICT)

        def check_selection():
            selected = list_failed_scans(self.library, name=name)
            if not selected or selected[0].get("review_load_id") != load_id:
                raise ApiError("The interrupted load changed. Check the saved loads again.", HTTPStatus.CONFLICT)

        if not self._inspection_lock.acquire(blocking=False):
            raise ApiError("A saved load is already being checked.", HTTPStatus.CONFLICT)
        try:
            source = dashboard.source(self.library)["key"]
            check_source(source)
            check_selection()
            # File checks and JPEG decoding run outside the catalogue lock.
            result = inspect(self.library, name, load_id=load_id)
            check_selection()
            check_source(source)
            return {"name": name, "load_id": load_id, **result}
        except (capture.CaptureError, OSError, ValueError) as exc:
            raise ApiError(f"Couldn’t check this saved load. {exc}", HTTPStatus.CONFLICT) from exc
        finally:
            self._inspection_lock.release()

    def recover_failed_scan(self, options: dict) -> dict:
        """Add only the checked consecutive positions. Keep the whole stopped load for reconciliation."""
        name, load_id, expected = options.get("name"), options.get("load_id"), options.get("library_key")
        decision = copy.deepcopy(options.get("decision"))
        if (set(options) != {"name", "load_id", "library_key", "add_pairs", "decision"}
                or options.get("add_pairs") is not True or not isinstance(decision, dict)
                or not isinstance(name, str) or not name or not isinstance(load_id, str) or not load_id
                or decision.get("load_id") != load_id or decision.get("reconciled") is not True):
            raise ApiError("Review each physical position before adding saved pairs.")

        def current():
            if expected != dashboard.source(self.library)["key"]:
                raise ApiError("The library changed. Reopen the original saved load.", HTTPStatus.CONFLICT)
            selected = list_failed_scans(self.library, name=name)
            if not selected or selected[0].get("review_load_id") != load_id:
                raise ApiError("The interrupted load changed. Check the saved loads again.", HTTPStatus.CONFLICT)

        def work(job: Job) -> str:
            job.stoppable = True
            job.say("Checking the original saved pages and your choices. No cards will feed.")
            current()
            rows = recovery_transfer.recover(
                self.library, name, load_id, decision, stop_event=job.stop,
                on_progress=lambda done, total, _: self._cropping(job, done, total))
            job.stoppable = False
            pending = decision["expected_positions"] - len(rows)
            count = "1 position stays" if pending == 1 else f"{pending} positions stay"
            return f"{self._added(job, rows)}; {count} outside the catalogue. All originals remain in Saved scans."

        with self.lock:
            current()
            if self._inspection_lock.locked():
                raise ApiError("Wait for the current comparison to finish.", HTTPStatus.CONFLICT)
            try:
                prior = recovery_reservations.records(self.library).get(load_id)
                recovery_reservations.check_outcome(self.library, load_id, prior)
            except capture.CaptureError as error:
                raise ApiError(str(error), HTTPStatus.CONFLICT) from error
            if prior and prior.published:
                raise ApiError("These positions were already added. Check the original load.", HTTPStatus.CONFLICT)
            return self.start(f"Add saved pairs from {name}", work, writes_catalogue=False,
                              lane=SCAN_LANE, kind="import", recovery_id=load_id)

    def retry_failed_scan(self, options: dict) -> dict:
        protected = capture_quality.protected_import(options)

        def work(job: Job) -> str:
            job.stoppable = True
            job.say(f"Retrying saved scan {folder.name} into {batch} ...")
            rows = capture.import_folder(
                folder, self.library, batch, single_sided, protected=protected,
                receipt=receipt, selection=revision,
                stop_event=job.stop, rescan=rescan, on_check=capture_quality.load_review(self, job, review),
                on_progress=lambda done, total, _: self._cropping(job, done, total))
            # (no rows: the app was ended after it had added these cards, and before it had removed their pages)
            summary = self._added(job, rows) if rows else capture.ALREADY_ADDED
            receipt.check()
            capture.retire_saved_scan(self.library, folder, selection=revision)
            return summary
        # Resolve the folder and reserve the lane under the same lock as discard. The worker
        # can then wait for a quality decision without holding the catalogue lock.
        with self.lock:
            folder, meta, revision = self._failed_scan_folder(options.get("name") or "", options.get("revision", ""))
            # The Retry form selects a saved load. Check the same copy and sides that
            # import_folder restores from its revision-bound acquisition settings.
            single_sided = meta.get("single_sided", bool(options.get("single_sided")))
            review = meta | {"single_sided": single_sided, "check_before_add": options.get("check_before_add")}
            receipt = capture.ImportSession(self.library, "saved", folder, activity=True)
            batch = str(meta.get("batch") or options.get("batch") or capture.failed_batch(folder.name)).strip()
            _check_batch(batch)
            rescan = rescan_center.prepare(self.library, options | {"batch": batch})
            return self.start(f"Retry {folder.name}", work, writes_catalogue=False, lane=SCAN_LANE, kind="import",
                              recovery_id=meta.get("load_id", ""))

    def delete_failed_scan(self, options: dict) -> dict:
        with self.lock:
            if self.running(SCAN_LANE):
                raise ApiError("Wait for the current scan or import to finish before discarding pages.",
                               HTTPStatus.CONFLICT)
            with capture.catalogue_lock(self.library):
                folder, meta, revision = self._failed_scan_folder(
                    options.get("name") or "", options.get("revision", ""))
                capture.set_aside_saved_scan(self.library, folder, meta, revision)
            return {"deleted": folder.name}

    def restore_failed_scan(self, options: dict) -> dict:
        with self.lock:
            if self.running(SCAN_LANE):
                raise ApiError("Wait for the current import to finish before restoring pages.", HTTPStatus.CONFLICT)
            try:
                name = capture.restore_saved_scan(self.library, options.get("id"), options.get("revision"))
            except (OSError, capture.CaptureError, ValueError) as exc:
                raise ApiError(f"Couldn’t restore the saved load. {exc}", HTTPStatus.CONFLICT) from exc
            return {"restored": name}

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
        held = identity_drafts.held_ids(self.library, rows)
        shared = activity.shared_images(self.library, rows)
        if any(r["card_id"] in shared and (batch is None or r["batch"] == batch) for r in rows):
            job.say(activity.SHARED_SCAN)
        held.update(shared)
        scoped = [row for row in rows if row["card_id"] not in held and (batch is None or row["batch"] == batch)]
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
        said = self._check_and_price(job, batch, read=True, redo=redo)
        said += rescan_center.join(self, job)

        settings = self.settings()
        _, rows = read_catalogue(self.library)
        places = load_places(rows, self.library)
        holds = evidence_checks.holds(self.library, rows, grading=True)
        photos = photo_groups(rows)
        price_issues = prices.price_issues(self.library, rows, holds=holds)
        rows = [prices.checked_quote(row, price_issues) for row in rows]
        aside = [row for row in rows
                 if (new is None or row["card_id"] in new)
                 and (batch is None or row["batch"] == batch)
                 and row.get(KEPT_APART_COLUMN) != "yes"
                 and set_aside(for_review(row | {"capture_source": "photo"} if row["card_id"] in photos else row,
                                          holds.get(row["card_id"], "")), settings)
                 and duplicates.original(row)]   # a second scan is no further card
        if aside:
            cards = []
            for row in aside:
                cid = row["card_id"]
                place, total = places[cid]
                if total:
                    cards.append(f"card {place} of {total} {(row.get('player') or cid).title()} "
                                 f"#{row.get('card_number') or '?'}")
                else:
                    cards.append(f"{cid} · Stack position unverified")
            # which ones is for the page's list and the notification: the message only says how many
            job.say("To set aside: " + ", ".join(cards))
            said.append(f"{len(aside)} to set aside")
            if settings["notify"]:
                box = new_batch or batch
                _app_attr('notify', notify)(f"{cards_of(len(aside))} to set aside" + (f" from {box}" if box else ""),
                       ", ".join(cards[:6]) + (f" and {len(cards) - 6} more" if len(cards) > 6 else ""))
        elif new:
            said.append("none to set aside")
        return "; ".join(said)

    def _unread(self, wanted: set[str]) -> int:
        """How many of some cards have not been read, as the catalogue is now."""
        _, rows = read_catalogue(self.library)
        remaining = wanted - identity_drafts.held_ids(self.library, rows)
        return sum(1 for row in rows if row["card_id"] in remaining and is_unread(row))

    @property
    def _price_retry(self) -> Path:
        return self.library / prices.PENDING_FILE

    def _set_price_pending(self, pending: bool) -> None:
        """Keep backups and changes to the library-wide obligation under the same lock."""
        with self.lock:
            if not pending:
                self._price_retry.unlink(missing_ok=True)
                self._allow_price_retry = True
            elif not self._price_retry.is_file():
                scanner_evidence.atomic_json(self._price_retry, {"step": STEP_PRICE})

    def _check_and_price(self, job: Job, batch: str | None = None, *, read: bool = False,
                         redo: bool = False) -> list[str]:
        """Optionally read first, check against the set lists, then look up local prices."""
        # The reader commits identities as it goes. Record the obligation *before* its
        # last write can make the queue look idle, even if the process never unwinds.
        # A box lookup can neither request nor complete a library-wide retry.
        if batch is None:
            self._set_price_pending(True)
        said = self._read(job, batch, redo) if read else []
        changed = self._check_sets(batch)
        if changed:
            said.append(f"{changed} checked against the list of their set")
        job.at(STEP_PRICE)
        job.say("Looking the prices up ...")
        try:
            looked_up, found = prices.price_library(self.library, batch=batch, say=self._price_remarks(job))
        except (prices.PriceError, pricedb.PriceDbError, OSError) as error:
            if batch is not None:
                raise
            message = f"Local prices pending ({error}). Check the guide or use Prices again. The scans are saved."
            job.went_wrong(message)
            return [*said, message]
        if batch is None:
            self._set_price_pending(False)   # a completed lookup includes a normal miss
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
        self.require_external_services()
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


    def identify(self, options: dict) -> dict:
        self.require_external_services()
        batch = str(options.get("batch") or "").strip() or None
        redo = bool(options.get("redo"))

        def work(job: Job) -> str:
            settings = self.settings()
            _, before = read_catalogue(self.library)
            held = identity_drafts.held_ids(self.library, before)
            wanted = {row["card_id"] for row in before if row["card_id"] not in held
                      and (batch is None or row["batch"] == batch) and (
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
            self._check_sets(batch)
            if not job.stop.is_set():
                for message in rescan_center.join(self, job):
                    job.say(message)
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
                protected = sum(map(protection.held, scoped))
                scoped = [row for row in scoped if not protection.held(row)]
                if protected and not scoped:
                    return f"Skipped {cards_of(protected)}. {protection.PAUSED}"
                fresh = [row for row in scoped if row.get("duplicate") != duplicates.RESCAN
                         and not any(row.get(k) for k in MEASURE_COLUMNS)]
                unchecked = 0
                if any(not row.get(capture.SIDES_COLUMN) for row in fresh):
                    # A background side correction would discard the draft tied to these scan bytes.
                    held = identity_drafts.held_ids(self.library, fresh)
                    held.update(activity.shared_images(self.library, rows))
                    fresh = [row for row in fresh if row["card_id"] not in held]
                    unchecked = sum(not row.get(capture.SIDES_COLUMN) for row in fresh)
                if unchecked:
                    job.say(f"Checking which side of {cards_of(unchecked)} is the front ...")
                    try:
                        swapped = fix_sides(self.library, fresh, owners=rows)
                    finally:   # also when it fails halfway: images have changed places by then
                        write_catalogue(self.library, columns, rows)
                else:
                    swapped = 0
            fronts = [row for row in scoped if row.get("front_file") and (self.library / row["front_file"]).is_file()]
            # Missing or incomplete evidence must never erase a previous measurement.
            todo = scoped if redo else [row for row in fronts if not row.get("centering_worst") or is_stale(row)]
            job.say(f"Measuring the centring and condition of {cards_of(len(todo))} ...")
            measured, review = measurement_review.measure(
                self, rows, {row["card_id"] for row in todo}, f"Assess · {batch or 'All boxes'}", job, preview=False)
            job.at("")
            if not review:
                return "Stopped. No measurement changes saved."
            message = f"Centring measured on {measured} of {cards_of(review['total'])}"
            if protected:
                message += f". Skipped {cards_of(protected)} in sleeves or holders"
            if swapped:
                message = (f"{cards_of(swapped)} had the back as the front and were put right; "
                           + message[0].lower() + message[1:])
            if review["protected"] or review["pending"]:
                message += f". {review['protected']} protected, {review['pending']} waiting in Measurement history."
            return message
        name = f"Assess ({batch})" if batch else "Assess"
        return self.start(name, work, writes_catalogue=False)

    def ai_grade_batch(self, options: dict) -> dict:
        """Have the AI grader grade the cards of one box, specific ``card_ids``, or all."""
        self.require_external_services()
        batch = str(options.get("batch") or "").strip() or None
        redo = bool(options.get("redo"))
        raw_ids = options.get("card_ids")
        wanted_ids: set[str] | None = None
        if raw_ids is not None:
            if not isinstance(raw_ids, list) or not raw_ids:
                raise ApiError("card_ids: a non-empty list of card IDs")
            wanted_ids = {str(cid).strip() for cid in raw_ids if str(cid).strip()}
            if not wanted_ids:
                raise ApiError("card_ids: a non-empty list of card IDs")

        def work(job: Job) -> str:
            job.stoppable = True
            _, rows = read_catalogue(self.library)
            scoped = [row for row in rows
                      if (batch is None or row["batch"] == batch)
                      and (wanted_ids is None or row["card_id"] in wanted_ids)]
            # An explicit selection requests a fresh grade. Skip file and network checks
            # for completed cards when only outstanding work was requested.
            candidates = [r for r in scoped if duplicates.original(r)
                          and (redo or wanted_ids is not None or not grader.completed(r))]
            holds = evidence_checks.holds(self.library, rows, {r["card_id"] for r in candidates}, grading=True)
            disputed = [r["card_id"] for r in candidates if r["card_id"] in holds]
            photos = photo_groups(rows)
            todo = [r for r in candidates if r["card_id"] not in holds and r["card_id"] not in photos
                    and grader.batch_eligible(r) and (self.library / r["front_file"]).is_file()
                    and (self.library / r["back_file"]).is_file()]
            returns = [cid for cid in disputed if holds[cid] == scan_backing.RETURN_REVIEW]
            if returns:
                job.say(f"Check PSA history for {', '.join(returns[:5])}.")
            other_holds = [cid for cid in disputed if holds[cid] != scan_backing.RETURN_REVIEW]
            if other_holds:
                job.say(f"Check the saved files and paired faces for {', '.join(other_holds[:5])}.")
            if not todo:
                if returns and not other_holds:
                    return scan_backing.RETURN_ADVICE
                if holds:
                    return "Check the saved images, original transfer and duplex pairs before grading."
                if any(protection.held(row) for row in scoped):
                    return protection.PAUSED
                if any(miscut.held(row) for row in scoped):
                    return "No cards are ready for AI grading. Standard grades are paused for possible miscuts."
                if wanted_ids is not None:
                    return "None of the selected cards can be graded. Check both faces and their measurements."
                return "No measured image pairs are ready for an AI grade."
            state = self.grader_state(refresh=True)
            if not state["reachable"]:
                raise grader.GraderError(f"The AI grader does not answer ({state['detail']})")
            job.say(f"AI grading {cards_of(len(todo))} ...")
            graded, problems = self._grade_cards(job, todo, state)
            job.at("")
            for problem in problems[-5:]:
                job.say(problem)
            if problems:
                job.went_wrong(f"{cards_of(len(todo) - graded)} could not be graded ({problems[-1]})"
                               if not job.stop.is_set() else "")
                self.grader_state(refresh=True)
            stopped = "Stopped: the grades so far are saved. " if job.stop.is_set() else ""
            paused = f". {cards_of(len(disputed))} held for scan review." if disputed else ""
            return f"{stopped}{graded} of {cards_of(len(todo) + len(disputed))} AI graded{paused}"

        name = (
            f"AI grade ({len(wanted_ids)} selected)"
            if wanted_ids is not None
            else (f"AI grade ({batch})" if batch else "AI grade")
        )
        return self.start(name, work, writes_catalogue=False)

    def price_box(self, options: dict) -> dict:
        # A dedicated route fails closed when a newer phone talks to a server that ignores batch.
        if not str(options.get("batch") or "").strip():
            raise ApiError("Choose a box to look up prices.")
        return self.prices(options)

    def prices(self, options: dict) -> dict:
        batch = str(options.get("batch") or "").strip() or None

        def work(job: Job) -> str:
            # first the lists of the sets: a card that was misread gets no prices
            self._check_sets(batch)
            job.say("Looking the prices up ...")
            looked_up, found = prices.price_library(self.library, redo=bool(options.get("redo")), batch=batch,
                                                    say=self._price_remarks(job))
            if batch is None:
                self._set_price_pending(False)
            if not looked_up:
                _, rows = read_catalogue(self.library)
                if any(miscut.held(row) and (batch is None or row["batch"] == batch) for row in rows):
                    return "No standard prices to look up. Copies flagged for miscuts are set aside."
                return "No identified cards to look up: identify the cards first"
            return f"Prices found for {found} of {looked_up} different cards"
        return self.start(f"Prices ({batch})" if batch else "Prices", work)

    def import_prices_csv(self, options: dict) -> dict:
        source = str(options.get("source") or "").strip()
        if self.mac_reader_only:
            try:
                parsed = urllib.parse.urlsplit(source)
            except ValueError as error:
                raise ApiError("Choose a local CSV file on this Mac.") from error
            if not source or parsed.scheme or parsed.netloc:
                raise ApiError("Mac reader only is on. Choose a local CSV file on this Mac.", HTTPStatus.CONFLICT)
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
        self.require_external_services()
        token = str(options.get("token") or "").strip() or None
        batch = str(options.get("batch") or "").strip() or None
        only_missing = bool(options.get("only_missing", True))
        redo = bool(options.get("redo"))

        def work(job: Job) -> str:
            job.stoppable = True
            self._check_sets(batch)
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


    def back_up(self, options: dict) -> dict:
        folder = str(options.get("folder") or "").strip()
        if not folder:
            raise ApiError("Give the folder that the backup goes into")

        def work(job: Job) -> str:
            job.say(f"Copying the library to {folder} ...")
            copied, total = backup.back_up(self.library, Path(folder))
            return f"Backup is up to date: {copied} of {total} file(s) copied to {folder}"
        return self.start("Backup", work, writes_catalogue=False)
