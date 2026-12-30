"""Only synthetic CardApp operations. The subprocess tests the lease without touching a scanner."""

import io
import json
import os
import select
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from card_grading import app, calibration, capture, dashboard, sane_client, scanner_guard
from card_grading.app_settings import ApiError, Job

SCAN = dict(batch="Box", device="epsonds:net:127.0.0.1", request_id="first-pass", loose_confirmed=True)
CALIBRATE = dict(device=SCAN["device"], profile="300-card", edge="A", request_id="second-pass", loose_confirmed=True)


def forbidden(*args, **kwargs):
    raise AssertionError("No scanner or network operations")


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(scanner_guard, "path", lambda: tmp_path / ".cardatlas-scanner.lock")
    for name in ("list_scanners", "find_scanner", "inspect_scanner", "scan_pages", "_epsonds_sane_env"):
        monkeypatch.setattr(capture, name, forbidden)
    for name in ("_load_libsane", "find_libsane"):
        monkeypatch.setattr(sane_client, name, forbidden)
    monkeypatch.setattr(calibration, "inspect_hardware", forbidden)
    for name in ("reader_state", "grader_state", "_go_on"):
        monkeypatch.setattr(app.CardApp, name, forbidden)
    service = app.CardApp(tmp_path / "library", "", "")
    service.library.mkdir()
    service.start = lambda name, work, **kw: work(Job(name, **kw))
    try:
        yield service
    finally:
        service.close()


@pytest.mark.parametrize("call,options", [("scan", SCAN), ("calibrate", CALIBRATE)])
def test_concurrent_process_fails_before_discovery_and_consumes_pass(api, call, options):
    # A second interpreter attempts the request while the first holds the interlock.
    script = """
import sys, subprocess
from pathlib import Path
from card_grading import app, capture, sane_client
def denied(*a, **kw):
    raise AssertionError("Second request reached device discovery or launch")
capture.list_scanners = capture.find_scanner = capture.inspect_scanner = capture.scan_pages = denied
capture._epsonds_sane_env = sane_client._load_libsane = sane_client.find_libsane = denied
subprocess.Popen = subprocess.run = denied
api = app.CardApp(Path(sys.argv[1]), "", "")
api.start = lambda name, work, **kw: work(app.Job(name, **kw))
try:
    getattr(api, sys.argv[2])(__import__("json").loads(sys.argv[3]))
except capture.CaptureError as error:
    assert "busy" in str(error)
else:
    raise AssertionError("Another pass was allowed")
"""
    with capture.scanner_session():
        child = subprocess.run([sys.executable, "-B", "-c", script, str(api.library), call, json.dumps(options)],
                               capture_output=True, text=True, timeout=10, check=False)
        assert child.returncode == 0, child.stderr
    with pytest.raises(capture.CaptureError, match="already requested"):
        getattr(api, call)(options)
    with capture.scanner_session():
        pass


def test_failed_thread_start_leaves_terminal_job_and_spent_confirmation(api, monkeypatch):
    del api.start

    def no_thread(*args):
        raise RuntimeError("thread creation failed")

    monkeypatch.setattr(threading.Thread, "start", no_thread)
    result = api.scan(SCAN)
    assert result["state"] == "failed" and "thread creation failed" in result["message"]
    assert not api.running("scan")
    with pytest.raises(capture.CaptureError, match="already requested"):
        api.scan(SCAN)


@pytest.mark.parametrize("call,options", [("scan", SCAN), ("calibrate", CALIBRATE)])
def test_library_replaced_during_discovery_blocks_launch(api, monkeypatch, call, options):
    key = dashboard.source(api.library)["key"]

    def replace():
        api.library.rename(api.library.with_name("prior"))
        api.library.mkdir()
        return [{"device": SCAN["device"], "preferred": True}]

    monkeypatch.setattr(capture, "list_scanners", replace)
    with pytest.raises(ApiError, match="library changed"):
        getattr(api, call)(options | {"library_key": key})
    assert not list(api.library.iterdir())
    with pytest.raises(ApiError, match="library changed"):
        getattr(api, call)(options | {"library_key": key})


def test_stopped_calibration_reports_surviving_files_and_does_not_publish(api, monkeypatch):
    monkeypatch.setattr(capture, "list_scanners", lambda: [{"device": SCAN["device"], "preferred": True}])

    def stopped(folder, **kw):
        kw["before_start"]()
        (folder / "page_0001.tif.part").write_bytes(b"partial")
        kw["stop_event"].set()
        raise capture.CaptureError("Scan was stopped")

    monkeypatch.setattr(capture, "scan_pages", stopped)
    with pytest.raises(capture.CaptureError, match="stopped.*1 incomplete") as error:
        api.calibrate(CALIBRATE)
    saved, = api.library.glob("calibration/*/*/page_0001.tif.part")
    assert str(saved.parent) in str(error.value)
    assert not calibration.history(api.library)["runs"]
    unfinished, = calibration.history(api.library)["unfinished"]
    assert unfinished["request_id"] == CALIBRATE["request_id"]
    assert api.library / unfinished["folder"] == saved.parent
    assert (unfinished["pages"], unfinished["incomplete"], unfinished["unassigned"]) == (1, 1, 0)
    assert not app.list_failed_scans(api.library)
    with pytest.raises(capture.CaptureError, match="already requested"):
        api.calibrate(CALIBRATE)


@pytest.mark.parametrize("prior_running", [False, True])
@pytest.mark.parametrize("call,options", [("scan", SCAN | {"request_id": "second-pass"}), ("calibrate", CALIBRATE)])
def test_no_late_launch_or_interrupted_replay(api, monkeypatch, prior_running, call, options):
    """Hold the second confirmation until another pass has stopped, with a partial page."""
    del api.start
    entered, finished = threading.Event(), threading.Event()
    launches = []
    original_ended = Job.ended

    def end(job, *args):
        original_ended(job, *args)
        finished.set()

    def interrupt(folder, *args, **kw):
        launches.append(folder)
        (folder / "page_0001.tif.part").write_bytes(b"partial bytes")
        entered.set()
        assert kw["stop_event"].wait(5)
        raise capture.CaptureError("Scan was stopped")

    monkeypatch.setattr(Job, "ended", end)
    monkeypatch.setattr(capture, "list_scanners", lambda: [{"device": SCAN["device"], "preferred": True}])
    monkeypatch.setattr(capture, "scan_pages", interrupt)
    reserve = api._reserve_feed

    def start_winner():
        api.scan(SCAN)
        assert entered.wait(5)

    def delayed(request, kind):
        receipt = reserve(request, kind)
        if request["request_id"] == options["request_id"]:
            if not prior_running:
                start_winner()
            api.cancel("scan")
            assert finished.wait(5)
        return receipt

    monkeypatch.setattr(api, "_reserve_feed", delayed)
    if prior_running:
        start_winner()
    with pytest.raises(ApiError, match="job changed") as conflict:
        getattr(api, call)(options)
    assert conflict.value.status == 409
    winner = api.jobs["scan"]
    assert winner.state == "failed" and winner.cancelled and winner.saved_scan == launches[0].name
    assert len(launches) == 1 and (launches[0] / "page_0001.tif.part").read_bytes() == b"partial bytes"
    monkeypatch.setattr(capture, "list_scanners", forbidden)
    with pytest.raises(capture.CaptureError, match="already requested"):
        api.scan(SCAN)
    with pytest.raises(capture.CaptureError, match="already requested"):
        getattr(api, call)(options)
    assert api.jobs["scan"] is winner
    reopened = app.CardApp(api.library, "", "")
    try:
        with pytest.raises(capture.CaptureError, match="already requested"):
            reopened.calibrate(CALIBRATE | {"request_id": SCAN["request_id"]})
        assert not reopened.jobs["scan"]
    finally:
        reopened.close()


def test_immediate_stop_before_worker_entry_keeps_receipt(api, monkeypatch):
    del api.start
    deferred = []
    monkeypatch.setattr(threading.Thread, "start", lambda thread: deferred.append(thread))
    assert api.scan(SCAN)["cancellable"] is True
    api.cancel("scan")
    worker, = deferred
    worker.run()
    job = api.jobs["scan"]
    assert job.cancelled and job.state == "failed" and "Stopped before starting" in job.message
    with pytest.raises(capture.CaptureError, match="already requested"):
        api.scan(SCAN)
    assert api.jobs["scan"] is job


def test_surviving_worker_keeps_its_parents_lease(api):
    """Closing the server's descriptor must not release a still-running worker."""
    script = """
import sys
from card_grading import scanner_guard
with scanner_guard.session(inherit=True):
    scanner_guard.claim_launch()
    print("locked", flush=True)
    sys.stdin.read(1)
"""
    initial = api.jobs_view()["feeder_revision"]
    assert initial and not scanner_guard.path().exists()
    folder = api.library / capture.FAILED_SCANS_DIR / "Box-20261228-010101"
    folder.mkdir(parents=True)
    page = folder / "page_0001.tif.part"
    page.write_bytes(b"pending")
    with capture.scanner_session() as fd, capture._running_scan(folder) as spool_fd:
        scanner_guard.begin_pass("")
        scanner_guard.claim_launch()
        with pytest.raises(capture.CaptureError, match="already attempted"), capture.scanner_session():
            scanner_guard.claim_launch()
        worker = subprocess.Popen([sys.executable, "-B", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  env=dict(os.environ) | {scanner_guard.FD_ENV: str(fd)}, pass_fds=(fd, spool_fd))
    try:
        assert select.select([worker.stdout], [], [], 10)[0] and worker.stdout.readline() == b"locked\n"
        assert scanner_guard.last_pass() == "busy" and api.jobs_view()["feeder_revision"] == ""
        assert not app.list_failed_scans(api.library)
        with pytest.raises(ApiError, match="still being scanned"):
            api.delete_failed_scan({"name": folder.name})
        with pytest.raises(capture.CaptureError, match="busy"), capture.scanner_session():
            pytest.fail("The surviving worker lost its lease.")
    finally:
        worker.communicate(b"x", timeout=10)
    assert worker.returncode == 0
    assert page.read_bytes() == b"pending" and capture.is_saved_scan(folder)
    current = api.jobs_view()["feeder_revision"]
    assert current and current != initial
    with capture.scanner_session(), pytest.raises(capture.CaptureError, match="Another scanner job"):
        scanner_guard.begin_pass("")


@pytest.mark.parametrize("invalid", ["", "not a descriptor", "0", "-1", "9" * 80, "wrong file"])
def test_unverifiable_worker_cannot_fall_back_to_fresh_lease(api, tmp_path, invalid, monkeypatch):
    other = tmp_path / "ordinary-file"
    with other.open("w+") as unrelated:
        monkeypatch.setenv(scanner_guard.FD_ENV, str(unrelated.fileno()) if invalid == "wrong file" else invalid)
        monkeypatch.setattr(sane_client, "_cmd_scan", forbidden)
        assert sane_client.main(["scan", "--confirm-loose", "--device", SCAN["device"],
                                 "--output-dir", str(tmp_path)]) == 1
    assert not other.read_bytes() and not scanner_guard.path().exists()


@pytest.mark.parametrize("kind", ["symlink", "hard link", "user file", "corrupt", "directory"])
def test_interlock_preserves_unknown_files_and_withholds_permission(api, tmp_path, kind):
    path = scanner_guard.path()
    other = tmp_path / "notes"
    other.write_text("keep these notes")
    if kind == "symlink":
        path.symlink_to(other)
    elif kind == "hard link":
        path.hardlink_to(other)
    elif kind == "directory":
        path.mkdir()
    else:
        path.write_bytes(other.read_bytes() if kind == "user file" else b"CardAtlas 0000")
    assert scanner_guard.last_pass() == "unavailable" and api.jobs_view()["feeder_revision"] == ""
    with pytest.raises(capture.CaptureError, match="Cannot verify"), capture.scanner_session():
        scanner_guard.begin_pass()
    assert other.read_text() == "keep these notes"
    if kind == "user file":
        assert path.read_bytes() == other.read_bytes()


@pytest.mark.parametrize("call,options", [("scan", SCAN), ("calibrate", CALIBRATE)])
@pytest.mark.parametrize("stamp", ["before-restart", "before-pass", "", None, 0, 1, [], True])
def test_stale_revision_consumed_before_discovery(api, call, options, stamp):
    if stamp == "before-restart":
        prior = app.CardApp(api.library, "", "")
        try:
            stamp = prior.jobs_view()["feeder_revision"]
        finally:
            prior.close()
    elif stamp == "before-pass":
        stamp = api.jobs_view()["feeder_revision"]
        with capture.scanner_session():
            scanner_guard.claim_launch()
    with pytest.raises(ApiError, match="job changed") as conflict:
        getattr(api, call)(options | {"feeder_revision": stamp})
    assert conflict.value.status == 409
    with pytest.raises(capture.CaptureError, match="already requested"):
        getattr(api, call)(options | {"feeder_revision": api.jobs_view()["feeder_revision"]})
    assert api.jobs["scan"] is None


def post(api, path, options, during_read=lambda: None):
    """Dispatch a delayed HTTP body in memory, without a server or socket."""
    class Stream(io.BytesIO):
        def read(self, size):
            during_read()
            return super().read(size)

    handler = object.__new__(app.make_handler(api))
    raw = json.dumps(options).encode()
    handler.rfile = Stream(raw)
    handler.path = path
    handler.headers = {"Host": "localhost", "Content-Length": str(len(raw)),
                       "X-Card-Library": dashboard.source(api.library)["key"]}
    answers = []
    handler._json = lambda obj, status=200: answers.append((int(status), obj))
    handler.do_POST()
    answer, = answers
    return answer


@pytest.mark.parametrize("path,settings", [("/api/scan", SCAN), ("/api/calibration", CALIBRATE)])
@pytest.mark.parametrize("suffix", ["", "/v1"])
def test_http_confirmation_cannot_span_another_pass_or_lack_revision(api, path, settings, suffix):
    path += suffix
    before = api.jobs_view()["feeder_revision"]
    assert post(api, path, settings)[0] == 409

    def new_pass():
        with capture.scanner_session():
            scanner_guard.claim_launch()
            assert api.jobs_view()["feeder_revision"] == ""

    assert post(api, path, settings | dict(request_id="other-pass", feeder_revision=before), new_pass)[0] == 409
    assert api.jobs["scan"] is None


@pytest.mark.parametrize("path,settings", [
    ("/api/scan", SCAN),
    ("/api/scan/ff680w", SCAN | dict(resolution=600, full_area=False, single_sided=False, pilot_cards=1)),
    ("/api/calibration", CALIBRATE),
])
def test_versioned_pass_uses_same_guards_and_cannot_replay_on_old_path(api, path, settings, monkeypatch):
    from card_grading import card_driver, strict_jpeg

    monkeypatch.setattr(card_driver, "pilot_available", lambda: True)
    monkeypatch.setattr(strict_jpeg, "decoder", lambda: forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: True)
    assert api.ping()["feeder_routes_v1"] is True
    submitted = []

    def take_receipt(name, work, **options):
        submitted.append(options["request_id"])
        return {"request_id": options["request_id"]}

    api.start = take_receipt  # Accept the job but never run discovery or transport.
    body = settings | {"feeder_revision": api.jobs_view()["feeder_revision"]}
    assert post(api, path + "/v2", body)[0] == 404
    assert post(api, path + "/v1", body | dict(library_key="changed"))[0] == 409
    assert post(api, path + "/v1", body | dict(loose_confirmed=False))[0] == 400
    assert post(api, path + "/v1", body) == (200, {"request_id": settings["request_id"]})
    # Treat the first reply as lost. Both paths must share the spent receipt.
    for attempt in (path + "/v1", path):
        status, result = post(api, attempt, body)
        assert status == 409 and "already requested" in result["error"]
    assert submitted == [settings["request_id"]]


def test_versioned_inspection_and_discovery_only_dispatch_the_reviewed_action(api, monkeypatch):
    recorded = []
    monkeypatch.setattr(api, "list_scanners", lambda: recorded.append("discover") or {"installed": True})
    monkeypatch.setattr(api, "inspect_scanner", lambda body: recorded.append(body) or {"kind": "inspection"})
    handler = object.__new__(app.make_handler(api))
    handler.headers = {"Host": "localhost", "X-Card-Library": dashboard.source(api.library)["key"]}
    answers = []
    handler._json = lambda obj, status=200: answers.append((int(status), obj))
    handler.path = "/api/scanners/v1"
    handler.do_GET()
    assert answers == [(200, {"installed": True})]
    assert post(api, "/api/calibration/inspect/v1", {"device": SCAN["device"]}) == (200, {"kind": "inspection"})
    assert recorded == ["discover", {"device": SCAN["device"]}]


@pytest.mark.parametrize("old", [{}, {"lane": "work"}])
def test_delayed_legacy_stop_does_not_select_new_work(api, old):
    def running():
        job = Job("Label and score", False, lane="work", kind="pipeline")
        job.stoppable = True
        api.jobs["work"] = job
        return job

    first = running()
    assert post(api, "/api/cancel", old, running)[0] == 409
    second = api.jobs["work"]
    assert second is not first and not first.cancelled and not second.cancelled
    assert post(api, "/api/cancel", old)[0] == 200
    assert second.cancelled


@pytest.mark.parametrize("identified", [False, True])
def test_delayed_stop_never_interrupts_a_different_pass(api, identified):
    def running(key):
        job = Job("Scanning", False, lane="scan", kind="scan", request_id=key)
        job.stoppable = True
        api.jobs["scan"] = job
        return job

    first = running("first-pass")
    old = {"lane": "scan"} | ({"request_id": first.request_id} if identified else {})
    assert post(api, "/api/cancel", old, lambda: running("next-pass"))[0] == 409
    second = api.jobs["scan"]
    assert post(api, "/api/cancel", {"lane": "scan", "request_id": first.request_id})[0] == 409
    assert not first.stop.is_set() and not second.stop.is_set()
    assert post(api, "/api/cancel", {"lane": "scan", "request_id": second.request_id})[0] == 200
    assert second.stop.is_set()


@pytest.mark.parametrize("name", ["page_0003.raw.part", "page_0002.tif.tmp", "unassigned.part"])
def test_extra_transfer_never_enters_calibration_comparison(api, monkeypatch, name):
    def extra(folder, **options):
        files = [folder / f"page_{i:04}.tif" for i in (1, 2)]
        for file in [*files, folder / name]:
            file.write_bytes(b"untouched")
        return files

    monkeypatch.setattr(capture, "list_scanners", lambda: [{"device": SCAN["device"], "preferred": True}])
    monkeypatch.setattr(capture, "scan_pages", extra)
    monkeypatch.setattr(calibration, "analyse_pair", forbidden)
    with pytest.raises(capture.CaptureError, match="Partial scans were kept"):
        api.calibrate(CALIBRATE)
    history = calibration.history(api.library)
    unfinished, = history["unfinished"]
    assert not history["runs"] and not history["comparison"]["leaders"]
    assert (api.library / unfinished["folder"] / name).read_bytes() == b"untouched"


def test_unverified_adjustment_blocks_all_libraries_until_the_matching_recovery(api, tmp_path):
    record = api.library / "pending.json"
    record.write_text("{}")
    with capture.scanner_session():
        scanner_guard.claim_launch()
        scanner_guard.trial_pending(record)
    assert api.jobs_view()["feeder_revision"] == ""
    for other in [None, tmp_path / "another" / "pending.json"]:
        with pytest.raises(capture.CaptureError, match="pending"), scanner_guard.session(recovery=other):
            pytest.fail("An unresolved adjustment can only be addressed in its original library.")
    with scanner_guard.session(recovery=record):
        with pytest.raises(capture.CaptureError):
            scanner_guard.trial_finished(record)
        with pytest.raises(capture.CaptureError):
            scanner_guard.claim_launch()
        archive = api.library / ("f" * 32)
        archive.mkdir()
        (archive / "restored.json").write_text("an older run")
        record.rename(archive / "saved.json")
        assert not scanner_guard.completed_trial(record)
    with pytest.raises(capture.CaptureError, match="pending"), scanner_guard.session(recovery=record):
        pytest.fail("An older restoration cannot release a new hold.")
    (archive / "saved.json").rename(archive / "restored.json")
    with scanner_guard.session(recovery=record):
        assert scanner_guard.completed_trial(record)
        scanner_guard.trial_finished(record)
    assert api.jobs_view()["feeder_revision"]


@pytest.mark.parametrize("action", ["jobs", "stale request", pytest.param("other server", marks=pytest.mark.skipif(
    sys.platform != "darwin", reason="Darwin can query the scanner's flock without taking a shared lease"))])
def test_poll_does_not_cancel_an_accepted_worker(api, action, monkeypatch, tmp_path):
    """Schedule the worker between a poll opening the receipt and reading its contents."""
    with capture.scanner_session():
        pass  # An existing receipt file, even before the first pass.
    del api.start
    pending, calls = [], []
    monkeypatch.setattr(threading.Thread, "start", lambda thread: pending.append(thread))
    monkeypatch.setattr(capture, "find_scanner", lambda: calls.append("discovery"))
    request = dict(batch="Box", loose_confirmed=True, request_id="fresh-load",
                   feeder_revision=api.jobs_view()["feeder_revision"])
    assert api.scan(request)["state"] == "running"
    read = scanner_guard._read

    def interleave(fd):
        if pending:
            pending.pop().run()
        return read(fd)

    monkeypatch.setattr(scanner_guard, "_read", interleave)
    if action == "jobs":
        snapshot = api.jobs_view()
        assert snapshot["scan"]["state"] == "running" and not snapshot["feeder_revision"]
    elif action == "stale request":
        with pytest.raises(ApiError, match="job changed"):
            api.scan(request | {"request_id": "other-pass"})
    else:
        observer = app.CardApp(tmp_path / "other", "", "")
        try:
            observer.library.mkdir()
            observer.jobs_view()
        finally:
            observer.close()
    if pending:
        pending.pop().run()
    assert api.jobs["scan"].state == "failed"
    assert "The card scanner was not found" in api.jobs["scan"].message
    assert calls == ["discovery"]
    with pytest.raises(capture.CaptureError, match="already requested"):
        api.scan(request)


@pytest.mark.parametrize("overlap", [False, True], ids=["stale", "concurrent"])
@pytest.mark.parametrize("winner", [0, 1])
def test_accepted_in_two_apps_only_one_launch(api, tmp_path, monkeypatch, overlap, winner):
    del api.start
    second = app.CardApp(tmp_path / "second", "", "")
    second.library.mkdir()
    first, other = (api, second) if winner == 0 else (second, api)
    launches = []
    discoveries = []
    entered = threading.Event()
    release = threading.Event()

    def discovery():
        discoveries.append("discovery")
        return [{"device": SCAN["device"], "preferred": True}]

    def simulated(library, *args, **kwargs):
        kwargs["before_feed"]()
        scanner_guard.claim_launch()
        launches.append(library)
        entered.set()
        assert release.wait(4)
        raise capture.CaptureError("simulated pass stopped")

    monkeypatch.setattr(capture, "list_scanners", discovery)
    monkeypatch.setattr(capture, "scan_into_library", simulated)
    threads = []
    try:
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", lambda thread: threads.append(thread))
            requests = []
            for service in [api, second]:
                request = SCAN | {"feeder_revision": service.jobs_view()["feeder_revision"]}
                requests.append(request)
                assert service.scan(request)["state"] == "running"
            assert len(threads) == 2
        worker = threads[winner]
        late = threads[1 - winner]
        worker.start()
        try:
            assert entered.wait(4)
            assert scanner_guard.last_pass() == "busy"
            assert all(x.jobs_view()["feeder_revision"] == "" for x in [first, other])
            if overlap:
                late.start()
                late.join(4)
                assert not late.is_alive() and "busy" in other.jobs["scan"].message
        finally:
            release.set()
            worker.join(4)
        if not overlap:
            late.start()
            late.join(4)
            assert not late.is_alive() and "Another scanner job" in other.jobs["scan"].message
        assert first.jobs["scan"].message == "simulated pass stopped"
        assert launches == [first.library] and discoveries == ["discovery"]
        for service, req in zip([api, second], requests, strict=True):
            fresh = service.jobs_view()["feeder_revision"]
            assert fresh and fresh != req["feeder_revision"]
            with pytest.raises(capture.CaptureError, match="already requested"):
                service.scan(req | {"feeder_revision": fresh})
            with pytest.raises(ApiError, match="job changed"):
                service.scan(req | {"request_id": "old-view"})
            with pytest.raises(capture.CaptureError, match="already requested"):
                service.scan(req | {"request_id": "old-view", "feeder_revision": fresh})
        assert launches == [first.library] and discoveries == ["discovery"]
    finally:
        release.set()
        second.close()


@pytest.mark.parametrize("fallback", [False, True])
def test_duplicate_fd_remains_busy_before_during_and_after_owner(api, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(scanner_guard, "sys", SimpleNamespace(platform="linux"), raising=False)
    prior = api.jobs_view()["feeder_revision"]
    assert prior and not scanner_guard.path().exists()
    with scanner_guard.session() as fd:
        scanner_guard.begin_pass("")
        scanner_guard.claim_launch()
        inherited = os.dup(fd)
        assert scanner_guard.last_pass() == "busy"
    try:
        assert scanner_guard.last_pass() == "busy"
        assert api.jobs_view()["feeder_revision"] == ""
        monkeypatch.setenv(scanner_guard.FD_ENV, str(inherited))
        with scanner_guard.session(inherit=True):
            assert scanner_guard.last_pass() == "busy"
            scanner_guard.claim_launch()
            with pytest.raises(capture.CaptureError, match="already attempted"):
                scanner_guard.claim_launch()
        with pytest.raises(capture.CaptureError, match="busy"), scanner_guard.session():
            pytest.fail("Parent lost exclusive lease")
        assert not api.jobs_view()["feeder_revision"]
    finally:
        os.close(inherited)
    assert scanner_guard.last_pass().startswith("CardAtlas ")
    assert api.jobs_view()["feeder_revision"] not in ["", prior]
    with pytest.raises(ApiError, match="job changed"):
        api.scan(SCAN | {"feeder_revision": prior})


@pytest.mark.skipif(sys.platform != "darwin", reason="requires Darwin F_GETLK")
def test_active_worker_entered_mid_poll_is_never_authorized(api, monkeypatch):
    with scanner_guard.session():
        pass
    entered = []
    original = scanner_guard._read

    def before_read(fd):
        monkeypatch.setattr(scanner_guard, "_read", original)
        with scanner_guard.session() as inner:
            scanner_guard.claim_launch()
            entered.append(os.dup(inner))
        return original(fd)

    monkeypatch.setattr(scanner_guard, "_read", before_read)
    try:
        assert api.jobs_view()["feeder_revision"] == ""
        assert len(entered) == 1 and scanner_guard.last_pass() == "busy"
    finally:
        for fd in entered:
            os.close(fd)
    assert api.jobs_view()["feeder_revision"]
