"""Keep every test behind process and discovery stubs, including invalid requests."""

import contextlib
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from card_grading import app, capture, card_driver, protection, sane_client, scanner_evidence
from card_grading.app_settings import ApiError, Job

ENDPOINT = "epsonds:net:127.0.0.1"
OPTIONS = dict(batch="Box", resolution=600, single_sided=False, full_area=False,
               loose_confirmed=True, request_id="confirmed-one", device=ENDPOINT)
CALIBRATION = dict(profile="300-card", edge="A", loose_confirmed=True, request_id="confirmed-one", device=ENDPOINT)
STOCK = capture.scan_pages
FIND = capture.find_scanner


def forbidden(*_, **__):
    pytest.fail("No process, device or model operation was expected")


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    for name in ("find_scanner", "inspect_scanner", "list_scanners", "scan_pages"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(capture, "_epsonds_sane_env", lambda **_: contextlib.nullcontext({}))
    monkeypatch.setattr(capture.subprocess, "Popen", forbidden)
    monkeypatch.setattr(capture.subprocess, "run", forbidden)
    monkeypatch.setattr(capture, "scanner_installed", lambda: True)
    monkeypatch.setattr(sane_client, "_load_libsane", forbidden)
    monkeypatch.setattr(card_driver, "pilot_available", lambda: True)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(app.CardApp, "grader_state", forbidden)
    monkeypatch.setattr(app.CardApp, "reader_state", forbidden)
    monkeypatch.setattr(app, "PIPELINE_START_SECONDS", None)


@pytest.fixture
def api(tmp_path):
    service = app.CardApp(tmp_path / "library", "", "")
    service.start = lambda name, work, **kw: work(Job(name, **kw))
    yield service
    service.close()


def pair(folder):
    folder.mkdir(parents=True)
    for i, color in enumerate(((50, 55, 60), (130, 86, 74)), 1):
        card = Image.new("RGB", (750, 1050), (245, 246, 240))
        card.paste(color, (60, 60, 690, 990))
        for y in range(120, 910, 8 + i * 3):
            card.paste((220, 210, 105), (88, y, 657, y + 2))
        card.save(folder / f"page_{i:04d}.tif", dpi=(300, 300))
    return folder


@pytest.mark.parametrize("abbreviation", ["--c", "--confirm", "--confirm-loos"])
def test_no_abbreviation_for_consent(tmp_path, abbreviation):
    with pytest.raises(SystemExit) as exc:
        capture.main(["--library", str(tmp_path), "--batch", "Box", abbreviation])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        sane_client.main(["scan", "--device", ENDPOINT, "--output-dir", str(tmp_path), abbreviation])
    assert exc.value.code == 2
    assert not list(tmp_path.iterdir())


def test_no_unrelated_or_ambiguous_default(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "find_scanner", FIND)
    for devices in ([], ["printer:123"], [ENDPOINT, "epsonds:libusb:004:011"]):
        found = capture._parse_scanner_lines("\n".join(devices))
        monkeypatch.setattr(capture, "list_scanners", lambda found=found: found)
        with pytest.raises(capture.CaptureError, match="scanner"):
            STOCK(tmp_path, operator_confirmed=True)


@pytest.mark.parametrize("override", ["--batch-count=20", "--batch=/tmp/%d", "--device-name=other",
                                      "--source=ADF", "--adf-skew=yes", "--resolution=75", "-dother"])
def test_extra_flags_cannot_change_the_confirmed_device_count_or_geometry(tmp_path, override):
    with pytest.raises(capture.CaptureError, match="extra scanner option"):
        STOCK(tmp_path, device=ENDPOINT, operator_confirmed=True, extra_options=(override,))
    assert sane_client.main(["scan", "--device", ENDPOINT, "--output-dir", str(tmp_path),
                             "--confirm-loose", "--extra-option=" + override]) == 1


@pytest.mark.parametrize("pilot", [0, 1])
def test_stop_before_discovery_and_just_before_launch(tmp_path, monkeypatch, pilot):
    plugin = tmp_path / "stub"
    plugin.touch()
    monkeypatch.setattr(card_driver, "PLUGIN", plugin)
    event = threading.Event()
    event.set()
    with pytest.raises(capture.CaptureError, match="before starting"):
        STOCK(tmp_path, operator_confirmed=True, stop_event=event, pilot_cards=pilot)
    event.clear()

    @contextlib.contextmanager
    def cancel(**kwargs):
        event.set()
        yield {}

    monkeypatch.setattr(capture, "_epsonds_sane_env", cancel)
    with pytest.raises(capture.CaptureError, match="before starting"):
        STOCK(tmp_path, device=ENDPOINT, operator_confirmed=True, stop_event=event, pilot_cards=pilot, resolution=600)
    assert event.is_set() and not capture._ACTIVE_SCAN_COUNT


def test_server_closure_and_pending_recovery_block_scan_and_calibration(api):
    marker = api.library / "calibration/lead-trials/pending.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("{}")
    for error in ("pending", "Stopped"):
        with pytest.raises(capture.CaptureError if error == "pending" else ApiError, match=error):
            api.scan(OPTIONS)
        with pytest.raises(capture.CaptureError if error == "pending" else ApiError, match=error):
            api.calibrate(CALIBRATION)
        marker.unlink(missing_ok=True)
        api.close()


def test_pending_adjustment_during_calibration_setup_blocks_launch(api, monkeypatch):
    @contextlib.contextmanager
    def recovery(**kwargs):
        marker = api.library / "calibration/lead-trials/pending.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("{}")
        yield {}

    monkeypatch.setattr(capture, "scan_pages", STOCK)
    monkeypatch.setattr(capture, "_epsonds_sane_env", recovery)
    monkeypatch.setattr(capture, "list_scanners", lambda: [dict(device=ENDPOINT, preferred=True)])
    with pytest.raises(capture.CaptureError, match="pending"):
        api.calibrate(CALIBRATION)


def test_direct_request_is_one_use_even_if_previous_attempt_jammed(tmp_path, monkeypatch):
    attempts = []

    def jam(*a, **kw):
        attempts.append(kw)
        raise capture.CaptureError("simulated jam")

    monkeypatch.setattr(capture, "scan_pages", jam)
    for expected in ("simulated jam", "already requested"):
        with pytest.raises(capture.CaptureError, match=expected):
            capture.scan_into_library(tmp_path, "Box", device=ENDPOINT, request_id="load-once",
                                      operator_confirmed=True,
                                      rescan={"second_look": "yes", "rescan_target": "Box-0001"})
    assert len(attempts) == 1 and attempts[0]["one_card"] is True


@pytest.mark.parametrize("change", [{"triage": "submit"}, {"value": "1000"}, {"kept_apart": "yes"},
                                    {"miscut": "marked"}, {"miscut": "review"}])
def test_rescan_rechecks_eligibility_after_discovery(api, monkeypatch, change):
    row, = capture.import_folder(pair(api.library / "source"), api.library, "Box")

    def discovered():
        cols, rows = app.read_catalogue(api.library)
        rows[0].update(change)
        app.write_catalogue(api.library, cols, rows)
        return [dict(device=ENDPOINT, preferred=True)]

    monkeypatch.setattr(capture, "list_scanners", discovered)
    with pytest.raises(ApiError, match="rollers"):
        api.scan(OPTIONS | dict(second_look=True, rescan_target=row["card_id"]))
    assert not list((api.library / capture.FAILED_SCANS_DIR).glob("*"))


@pytest.mark.parametrize("devices", [["epsonds:libusb:001:002"], [ENDPOINT, ENDPOINT]])
def test_no_substitution_after_device_selection(api, monkeypatch, devices):
    monkeypatch.setattr(capture, "list_scanners", lambda: [dict(device=item, preferred=True) for item in devices])
    with pytest.raises(ApiError, match="unavailable"):
        api.scan(OPTIONS)
    with pytest.raises(capture.CaptureError, match="already requested"):
        api.scan(OPTIONS)


def test_saved_retry_keeps_declared_protection_and_never_queues_a_grade(api):
    saved = pair(api.library / capture.FAILED_SCANS_DIR / "Box-20261228-120000")
    capture._save_failed_meta(api.library, saved.name, {"single_sided": False, "dpi": 300, "turned_sides": []})
    assert api.ping()["protected_retries"]
    with pytest.raises(ApiError, match="protected"):
        api.retry_failed_scan({"name": saved.name, "protected": "yes"})
    api.retry_failed_scan({"name": saved.name, "protected": True})
    row, = app.read_catalogue(api.library)[1]
    assert row["protection"] == protection.MANUAL
    assert not api.waiting([row])["measure"] and not api.waiting([row])["grade"]
    assert (api.library / row["front_original"]).is_file()


def test_saved_protection_survives_a_second_interruption(api, monkeypatch):
    saved = pair(api.library / capture.FAILED_SCANS_DIR / "Box-20261228-120000")
    capture._save_failed_meta(api.library, saved.name, {"single_sided": False, "dpi": 300, "turned_sides": []})

    def interrupt(*args, **kwargs):
        assert kwargs["protected"] is True
        raise capture.ReviewStopped("review interrupted")

    with monkeypatch.context() as p:
        p.setattr(capture, "import_cards", interrupt)
        with pytest.raises(capture.ReviewStopped):
            api.retry_failed_scan({"name": saved.name, "protected": True})
    api.retry_failed_scan({"name": saved.name})
    row, = app.read_catalogue(api.library)[1]
    assert row["protection"] == protection.MANUAL
    assert not api.waiting([row])["grade"]


def test_targeted_scanimage_command_is_bounded(tmp_path, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        pair(tmp_path / "source")
        for page in (tmp_path / "source").glob("*.tif"):
            page.rename(tmp_path / page.name)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(capture.subprocess, "run", run)
    assert len(STOCK(tmp_path, device=ENDPOINT, operator_confirmed=True, one_card=True)) == 2
    assert "--batch-count=2" in commands[0] and "ADF Duplex" in commands[0] and len(commands) == 1
    assert "card_grading.sane_client" in commands[0] and "--one-card" in commands[0]


@pytest.mark.parametrize("extra", [
    [], ["--one-card"], ["--calibration"], ["--calibration", "--calibration-cards", "10"],
])
def test_helper_rejects_inconsistent_physical_counts(tmp_path, extra):
    assert sane_client.main(["scan", "--confirm-loose", "--device", ENDPOINT, "--output-dir", str(tmp_path),
                             "--batch-count=4", *extra]) == 1


def test_direct_sane_stops_without_requesting_a_third_page(tmp_path, monkeypatch, sane_profile):
    starts = []

    def start(handle):
        starts.append(True)
        assert len(starts) <= 2
        return sane_client.SANE_STATUS_GOOD

    def parameters(_, answer):
        answer._obj.format, answer._obj.depth = sane_client.SANE_FRAME_RGB, 8
        answer._obj.pixels_per_line, answer._obj.bytes_per_line, answer._obj.lines = 2, 6, 3
        return sane_client.SANE_STATUS_GOOD

    def lines(_, data, size, length):
        length._obj.value = 18
        return sane_client.SANE_STATUS_EOF

    def good(*args):
        return sane_client.SANE_STATUS_GOOD

    monkeypatch.setattr(sane_client, "_load_libsane", lambda *_: SimpleNamespace(
        sane_init=good, sane_open=good, sane_start=start, sane_get_parameters=parameters, sane_read=lines,
        sane_cancel=good, sane_close=good, sane_exit=good))
    assert sane_client.main(["scan", "--confirm-loose", "--device", ENDPOINT,
                             "--output-dir", str(tmp_path), "--one-card"]) == 0
    assert len(starts) == 2 and scanner_evidence.page_count(tmp_path) == 2


@pytest.mark.parametrize("action", [["--one-card"], ["--calibration"], ["--calibration", "--calibration-cards", "10"]])
@pytest.mark.parametrize("changed", [{"source": b"ADF Front"}, {"mode": b"Gray"}, {"resolution": 600},
                                     {"inexact": {"source"}}, {"inexact": {"mode"}}, {"inexact": {"resolution"}}])
def test_profile_readback_must_agree_before_the_first_start(tmp_path, monkeypatch, sane_profile, action, changed):
    def forbidden(*args):
        pytest.fail("A changed profile must never touch the feeder")

    def good(*args):
        return sane_client.SANE_STATUS_GOOD

    sane_profile.update(changed)
    monkeypatch.setattr(sane_client, "_load_libsane", lambda: SimpleNamespace(
        sane_init=good, sane_open=good, sane_close=good, sane_exit=good, sane_start=forbidden))
    assert sane_client.main(["scan", "--confirm-loose", "--device", ENDPOINT,
                             "--output-dir", str(tmp_path), *action]) != 0
    assert not (tmp_path / "page_0001.tif").exists()


@pytest.mark.parametrize("change", [{"card_count": 1}, {"profile": "300-card"}, {"capture_options": {}},
                                    {"calibration_cards": 1}, {"one_card": True}, {"source": "ADF Front"}])
def test_standard_scan_cannot_ignore_a_bound_profile(api, change):
    with pytest.raises(ApiError, match="No feed started"):
        api.scan(OPTIONS | change)
    with pytest.raises(ApiError, match="No feed started"):
        api.calibrate(CALIBRATION | {"pilot_cards": 1})
    assert not (api.library / ".scan_requests").exists()


@pytest.mark.parametrize("pilot", [False, True])
@pytest.mark.parametrize("phase", ["initial", "queued", "discovery", "launch", "validation", "eligible"])
def test_closer_rechecks_the_reviewed_copy_before_every_feed(api, monkeypatch, phase, pilot):
    row = {"card_id": "Box-0001", "batch": "Box", "kept_apart": "", "protection": "", "value": "1"}
    app.write_catalogue(api.library, list(row), [row])
    options = OPTIONS | dict(second_look=True, rescan_revision=api.library_revision(), closer_ids=[row["card_id"]])
    if pilot:
        options["pilot_cards"] = 1
    events = []

    def mark(when):
        if phase == when:
            change = {"value": "2"} if when == "initial" else {"protection": "manual"}
            app.write_catalogue(api.library, list(row), [row | change])

    def start(name, work, **kw):
        events.append("queued")
        mark("queued")
        return work(Job(name, **kw))

    def discover():
        events.append("discovery")
        mark("discovery")
        return [{"device": ENDPOINT, "preferred": True}]

    def launch(*a, **kw):
        events.append("launch")
        mark("launch")
        original = app.evidence_checks.holds

        def changing(*args, **kwargs):
            result = original(*args, **kwargs)
            mark("validation")
            return result

        monkeypatch.setattr(app.evidence_checks, "holds", changing)
        kw["before_start"]()
        events.append("started")
        raise capture.CaptureError("stub stopped")

    monkeypatch.setattr(api, "start", start)
    monkeypatch.setattr(capture, "list_scanners", discover)
    monkeypatch.setattr(capture, "scan_pages", launch)
    mark("initial")
    if phase == "eligible":
        with pytest.raises(capture.CaptureError, match="stub stopped"):
            api.scan(options, pilot=pilot)
    else:
        with pytest.raises(ApiError, match="library changed|Closer look"):
            api.scan(options, pilot=pilot)
    stages = ["initial", "queued", "discovery", "launch", "eligible"]
    stop = "launch" if phase == "validation" else phase
    assert events == ["queued", "discovery", "launch", "started"][:stages.index(stop)]


def test_untargeted_feeder_rescan_requires_fresh_review_and_eligible_originals(api):
    row = {"card_id": "Box-0001", "batch": "Box", "kept_apart": "yes"}
    app.write_catalogue(api.library, list(row), [row])
    manual = OPTIONS | dict(second_look=True)
    with pytest.raises(ApiError, match="missing its review"):
        api.scan(manual)
    reviewed = manual | dict(rescan_revision=api.library_revision())
    for ids in ([], None, ["unknown"], [row["card_id"]], [row["card_id"]] * 2, [{}]):
        with pytest.raises(ApiError, match="Closer look"):
            api.scan(reviewed | dict(closer_ids=ids))
    assert not (api.library / ".scan_requests").exists()


@pytest.mark.parametrize("value", [
    {"single_sided": "false"}, {"flip": 1}, {"resolution": True}, {"resolution": 0}, {"resolution": 600.1},
    {"check_before_add": ""}, {"full_area": []}, {"protected": 0}, {"second_look": None}, {"rescan_target": []},
    {"rescan_step": 0}, {"rescan_revision": {}}, {"device": False},
])
def test_malformed_feeder_choices_cannot_change_a_confirmation(api, value):
    for pilot in (True, False):
        request = OPTIONS | ({"pilot_cards": 1} if pilot else {}) | value
        with pytest.raises(ApiError):
            api.scan(request, pilot=pilot)
    assert not (api.library / ".scan_requests").exists()


def test_queued_scan_uses_the_confirmed_form_even_if_reused(api, monkeypatch):
    options = OPTIONS | {"batch": "First", "flip": False}
    calls = []

    def start(name, work, **kw):
        options.update(request_id="later-request", batch="Second", flip=True, single_sided=True)
        return work(Job(name, **kw))

    def run_stub(library, box, dpi, device, **kw):
        kw["before_feed"]()
        calls.append((box, dpi, device, kw["request_id"], kw["flip"], kw["single_sided"]))
        raise capture.CaptureError("stub stopped")

    monkeypatch.setattr(api, "start", start)
    monkeypatch.setattr(capture, "list_scanners", lambda: [{"device": ENDPOINT, "preferred": True}])
    monkeypatch.setattr(capture, "scan_into_library", run_stub)
    with pytest.raises(capture.CaptureError, match="stub stopped"):
        api.scan(options)
    assert calls == [("First", 600, ENDPOINT, OPTIONS["request_id"], False, False)]
    assert not scanner_evidence._request_path(api.library, "later-request").exists()
