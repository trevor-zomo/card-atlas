"""Two-lane job orchestration, automatic background queue, and tool pipelines for CardApp."""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
import traceback
from http import HTTPStatus
from pathlib import Path

from card_grading import (
    backup,
    calibration,
    capture,
    card_driver,
    condition,
    duplicates,
    grader,
    identify,
    pricedb,
    prices,
    sets,
)
from card_grading.app_cards import (
    KEPT_APART_COLUMN,
    MEASURE_COLUMNS,
    borders_apart,
    cards_of,
    fix_sides,
    is_stale,
    is_unread,
    load_places,
    measure_centering,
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
    notify,
    read_catalogue,
    write_catalogue,
)


class PipelineMixin:
    """Mixin providing two-lane jobs, automatic queue progression, and batch tools for ``CardApp``."""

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

    def _added(self, job: Job, rows: list[dict], second_look: bool = False) -> str:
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
        job.card_ids = [row["card_id"] for row in rows]
        to_review = sum(row["status"] == capture.STATUS_REVIEW for row in rows)
        fronts_only = sum(row.get("note") == "no back image" for row in rows)
        look_alikes = sum(bool(row.get(duplicates.SAME_AS_COLUMN)) for row in rows)
        cut_off = sum(capture.is_cut_off(row) for row in rows)
        with self._pipeline_lock:
            self._new_cards |= {row["card_id"]: batch for row in rows}
        self._go_on()
        summary = [f"{cards_of(len(rows))} added to {batch}"]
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

    def watch(self) -> None:
        """Have the cards that wait worked through by themselves from here on (see ``_watch``)."""
        if self._watcher is None:
            start_delay = _app_attr("PIPELINE_START_SECONDS", PIPELINE_START_SECONDS)
            if start_delay is not None:   # what was left waiting when the app was stopped
                self._try_again_in(start_delay)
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
        retry_delay = _app_attr("PIPELINE_RETRY_SECONDS", PIPELINE_RETRY_SECONDS)
        if job.stop.is_set():
            self._retry_pause = retry_delay or 0.0
        elif auto and retry_delay is not None and (left[STEP_READ] or left[STEP_GRADE]):
            # cards still wait for a model server: tried again by themselves, at longer and longer
            # pauses while nothing comes of it
            got_on = any(left[step] < before[step] for step in left)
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

    def _grade_cards(self, job: Job, todo: list[dict], state: dict, give_way=lambda: False) -> tuple[int, list[str]]:
        """Have the AI grader grade cards, and save the grades as they come. Returns how many, and what failed.

        The grades are added to the catalogue as it is by then, a few cards at a time: a run that
        ends early keeps what it graded. A grader that fails card after card is not sent the rest.
        ``give_way`` is asked before every card whether to leave the rest for later.
        """
        total, graded, in_a_row = len(todo), 0, 0
        pending: dict[str, tuple] = {}
        problems: list[str] = []

        def save() -> None:
            nonlocal graded
            if not pending:
                return
            with self.lock:
                columns, rows = read_catalogue(self.library)
                current = {row["card_id"]: row for row in rows}
                same_grader = self.settings()[GRADER_URL] == state["url"]
                accepted = 0
                for key, (revision, result) in pending.items():
                    row = current.get(key)
                    if not row or not same_grader or grader.image_revision(self.library, row) != revision:
                        problems.append(f"{key}: images or grader changed, discarded stale grade")
                        continue
                    grader.apply_grade_to_row(row, result)
                    accepted += 1
                if accepted:
                    write_catalogue(self.library, columns, rows)
                graded += accepted
                pending.clear()

        job.at(STEP_GRADE, 0, total)
        try:
            for index, row in enumerate(todo, start=1):
                if job.stop.is_set() or give_way():
                    break
                front = self.library / row["front_file"]
                back = self.library / row["back_file"] if row.get("back_file") else None
                try:
                    revision = grader.image_revision(self.library, row)
                    result = grader.grade_for_model(
                        front, back if back is not None and back.is_file() else None, state)
                    pending[row["card_id"]] = revision, result
                    in_a_row = 0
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
        graded, problems = self._grade_cards(job, todo, state, give_way=lambda: bool(self._new_cards))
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
            return self._added(job, rows, bool(options.get("second_look")))
        return self.start(f"Scan into {batch}", work, writes_catalogue=False, lane=SCAN_LANE, kind="scan")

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

        def work(job: Job) -> str:
            job.say("Reading scanner capabilities and start positions. No card is needed.")
            report = calibration.inspect_hardware(self.library, self._calibration_device(selected))
            if report["warning"]:
                job.went_wrong(report["warning"])
            return "Scanner check saved. No card was fed and no scanner settings were changed."

        return self.start("Check scanner", work, writes_catalogue=False, lane=SCAN_LANE, kind="inspection")

    def calibrate(self, options: dict) -> dict:
        """Use the scanner lane without scheduling any library or grading work."""
        profile, edge = str(options.get("profile", "")), str(options.get("edge", ""))
        session = str(options.get("session", "new"))
        selected = str(options.get("device") or "")
        if not calibration.available(profile) or edge not in calibration.EDGES:
            raise ApiError("Choose a calibration setting and feed edge A or B")
        if session != "new" and not calibration.ID.fullmatch(session):
            raise ApiError("Invalid calibration session")

        def work(job: Job) -> str:
            job.stoppable = True
            job.say("Looking for the scanner…")
            device = self._calibration_device(selected)
            if job.stop.is_set():
                raise ApiError("Calibration stopped")
            job.at("scan")
            report = calibration.scan_pass(
                self.library, session, profile, edge, device,
                on_process=lambda proc: setattr(job, "process", proc), stop_event=job.stop,
                on_measure=lambda: job.at("measure"))
            if report["issues"]:
                job.went_wrong(" ".join(report["issues"]))
            return f"Calibration saved for edge {edge}. Both original pages are available under Scanner calibration."

        return self.start("Calibrate scanner", work, writes_catalogue=False, lane=SCAN_LANE, kind="calibration")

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
            return self._added(job, rows, bool(options.get("second_look")))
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
            summary = self._added(job, rows, bool(options.get("second_look")))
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
                _app_attr('notify', notify)(f"{cards_of(len(aside))} to set aside" + (f" from {box}" if box else ""),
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
        """Have the AI grader grade the cards of one box, specific ``card_ids``, or all."""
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
            state = self.grader_state(refresh=True)
            if not state["reachable"]:
                raise grader.GraderError(f"The AI grader does not answer ({state['detail']})")
            _, rows = read_catalogue(self.library)
            scoped = [row for row in rows
                      if (batch is None or row["batch"] == batch)
                      and (wanted_ids is None or row["card_id"] in wanted_ids)
                      and row.get(duplicates.DUPLICATE_COLUMN) != duplicates.RESCAN
                      and row.get("front_file") and (self.library / row["front_file"]).is_file()]
            todo = (
                scoped
                if (redo or wanted_ids is not None)
                else [row for row in scoped if not (row.get("ai_grade") and row.get("ai_probs"))]
            )
            if not todo:
                # (of a selection every card is graded, graded already or not: none left means none can be)
                if wanted_ids is not None:
                    return ("None of the selected cards can be graded: "
                            "a card needs the scan of its front, and a rescan is left out")
                return "Every scanned card has an AI grade already"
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
            return f"{stopped}{graded} of {cards_of(len(todo))} AI graded"

        name = (
            f"AI grade ({len(wanted_ids)} selected)"
            if wanted_ids is not None
            else (f"AI grade ({batch})" if batch else "AI grade")
        )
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


    def back_up(self, options: dict) -> dict:
        folder = str(options.get("folder") or "").strip()
        if not folder:
            raise ApiError("Give the folder that the backup goes into")

        def work(job: Job) -> str:
            job.say(f"Copying the library to {folder} ...")
            copied, total = backup.back_up(self.library, Path(folder))
            return f"Backup is up to date: {copied} of {total} file(s) copied to {folder}"
        return self.start("Backup", work, writes_catalogue=False)
