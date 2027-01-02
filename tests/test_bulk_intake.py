"""Recovery and evidence invariants. These tests cannot select or open a scanner."""
import random
import shutil
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import (  # noqa: E402
    activity,
    app,
    app_cards,
    app_settings,
    backup,
    capture,
    capture_quality,
    card_driver,
    duplicates,
    identify,
    prices,
    rescan_center,
    scanner_evidence,
)
from card_grading.app_settings import ApiError, Job  # noqa: E402

SCAN_ENTRY = capture.scan_pages
DEVICE = "epsonds:net:127.0.0.1"
PILOT = dict(batch="Stack", device=DEVICE, resolution=600, single_sided=False, full_area=False,
             pilot_cards=1, loose_confirmed=True, request_id="first-feed-confirmation")


def forbidden(*a, **kw):
    pytest.fail("No hardware, discovery or model calls in intake tests")


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in ("find_scanner", "inspect_scanner", "scan_pages", "list_scanners"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(app.CardApp, "reader_state", forbidden)
    monkeypatch.setattr(app.CardApp, "grader_state", forbidden)
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)
    monkeypatch.setattr(app, "PIPELINE_START_SECONDS", None)


def pages(folder, *args, **kwargs):
    folder.mkdir(exist_ok=True, parents=True)
    for i, color in enumerate(((178, 44, 98), (34, 52, 55)), 1):
        page = Image.new("RGB", (750, 1050), (245, 246, 240))
        page.paste(color, (60, 60, 690, 990))
        page.save(folder / f"page_{i:04d}.tif", dpi=(300, 300))
    return sorted(folder.glob("*.tif"))


def companion_pages(folder):
    for path in pages(folder):
        jpeg = path.with_suffix(".jpg")
        with Image.open(path) as source:
            source.save(jpeg, quality=100)
        with Image.open(jpeg) as data:
            data.save(path, dpi=(300, 300))
    transfer = {p.name: {"sha256": scanner_evidence.digest(p)} for p in folder.glob("page_*")}
    scanner_evidence.atomic_json(folder / "transfer.json", {"files": transfer})
    for name in ("raw_1.png", "saved_1.png", "crop_1.jpg", "crop_2.jpg"):
        Image.new("RGB", (100, 100)).save(folder / name)
    return transfer


def sync_api(library):
    service = app.CardApp(library, "", "")
    service.start = lambda name, work, **kw: work(Job(name, **kw))
    return service


def test_exact_transfer_archive_reorders_and_reopens_without_a_second_import(tmp_path):
    folder, lib = tmp_path / "source", tmp_path / "library"
    transfer = companion_pages(folder)
    row, = capture.import_folder(folder, lib, "Stack")
    stored, = app.read_catalogue(lib)[1]
    root = lib / scanner_evidence.ARCHIVES / stored["load_id"]
    manifest = scanner_evidence.read_object(root / "manifest.json")
    assert set(manifest["files"]) == set(transfer) | {"transfer.json"}
    assert all(scanner_evidence.digest(root / name) == scanner_evidence.digest(folder / name) == digest
               for name, digest in manifest["files"].items())
    assert {capture.archived_source(lib, stored, side).name for side in ("front", "back")} == set(manifest["pages"])
    assert row["card_id"] == stored["card_id"] == "Stack-0001"
    copied = tmp_path / "copy"
    shutil.copytree(folder, copied)
    assert capture.import_folder(copied, lib, "Other") == []
    assert len(app.read_catalogue(lib)[1]) == 1
    dest = tmp_path / "backup"
    dest.mkdir()
    backup.back_up(lib, dest)
    restored = dest / lib.name
    assert app.read_catalogue(restored)[1] == [stored]
    assert all(scanner_evidence.digest(restored / root.relative_to(lib) / name) == checksum
               for name, checksum in manifest["files"].items())
    (root / "page_0001.jpg").write_bytes(b"damaged archive")
    with pytest.raises(capture.CaptureError, match="changed"):
        capture.import_folder(folder, lib, "Stack")
    assert (root / "page_0001.jpg").read_bytes() == b"damaged archive"


@pytest.mark.parametrize("fault", [
    "gap", "extra", "part", "unexpected", "link", "JPEG", "hash", "inconsistent", "report", "missing",
    "bad_receipt", "missing_hash", "wrong_dpi",
])
def test_uncertain_transfer_never_pairs_or_deletes_files(tmp_path, fault):
    folder, library = tmp_path / "input", tmp_path / "out"
    companion_pages(folder)
    first, second = folder / "page_0001.tif", folder / "page_0002.tif"
    if fault == "gap":
        second.rename(folder / "page_0004.tif")
    elif fault == "extra":
        first.rename(folder / "page_0000.tif")
    elif fault == "part":
        (folder / "page_0003.part").write_bytes(b"half a transfer")
    elif fault == "unexpected":
        shutil.copyfile(first, folder / "leftover.tif")
    elif fault == "link":
        second.unlink()
        second.symlink_to(first)
    elif fault == "JPEG":
        first.with_suffix(".jpg").unlink()
    elif fault == "hash":
        first.write_bytes(b"damaged")
    elif fault == "inconsistent":
        (folder / "transfer.json").unlink()
        shutil.copy2(second, first)  # valid TIFF, different face
    elif fault == "report":
        scanner_evidence.atomic_json(folder / "report.json", {"issues": ["Position 1 has two different players."]})
    elif fault == "missing":
        scanner_evidence.atomic_json(folder / "request.json", {"card_count": 3})
    elif fault == "wrong_dpi":
        scanner_evidence.atomic_json(folder / "request.json", {"card_count": 1, "dpi": 600})
    elif fault == "missing_hash":
        scanner_evidence.atomic_json(folder / "transfer.json", {"files": {}})
    else:
        (folder / "sane.json").write_text('{"pages": [null,')
    before = {p: scanner_evidence.digest(p) for p in folder.iterdir()}
    with pytest.raises(capture.CaptureError):
        capture.import_folder(folder, library, "Box")
    assert before == {p: scanner_evidence.digest(p) for p in folder.iterdir()}
    assert not app.read_catalogue(library)[1]
    assert not list(library.rglob("manifest.json"))


def test_disk_failure_rolls_back_only_new_media_and_reuses_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan_pages", pages)
    unrelated = tmp_path / "images/Stack/note.jpg"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b"leave alone")
    with monkeypatch.context() as patch:
        def full(*a):
            raise OSError("simulated disk full")
        patch.setattr(capture, "write_catalogue", full)
        with pytest.raises(capture.CaptureError, match="disk full"):
            capture.scan_into_library(tmp_path, "Stack", operator_confirmed=True, device=DEVICE)
    assert list(unrelated.parent.iterdir()) == [unrelated]
    saved, = app.list_failed_scans(tmp_path)
    assert saved["pages"] == 2
    folder = tmp_path / capture.FAILED_SCANS_DIR / saved["name"]
    first, = capture.import_folder(folder, tmp_path, "Stack", single_sided=True)
    assert first["card_id"] == "Stack-0001" and first["back_file"]
    assert capture.import_folder(folder, tmp_path, "Stack") == []
    assert len(list(tmp_path.rglob("manifest.json"))) == 1
    assert unrelated.read_bytes() == b"leave alone"


def test_reported_failure_after_publication_never_removes_committed_files(tmp_path, monkeypatch):
    write = capture.write_catalogue

    def interrupted(*a):
        write(*a)
        raise OSError("late failure")

    monkeypatch.setattr(capture, "scan_pages", pages)
    monkeypatch.setattr(capture, "write_catalogue", interrupted)
    with pytest.raises(capture.CaptureError, match="late failure"):
        capture.scan_into_library(tmp_path, "Stack", operator_confirmed=True, device=DEVICE)
    folder, = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    assert capture.import_folder(folder, tmp_path, "Stack") == []
    row, = app.read_catalogue(tmp_path)[1]
    for side in ("front", "back"):
        assert (tmp_path / row[side + "_file"]).is_file()
        assert capture.archived_source(tmp_path, row, side).is_file()


def test_same_basename_cannot_inherit_a_target_or_orientation(tmp_path):
    library = tmp_path / "out"
    folder = tmp_path / "Box-20261228-101219"
    pages(folder)
    capture._save_failed_meta(library, folder.name, {"second_look": "yes", "rescan_target": "unrelated-0001",
                                                     "single_sided": True})
    row, = capture.import_folder(folder, library, "Box")
    assert not row.get("second_look") and not row.get("rescan_target") and row["back_file"]


@pytest.mark.parametrize("suffix", ["jpg", "part", "tif.part"])
def test_incomplete_transfer_remains_visible_and_cannot_be_paired(tmp_path, monkeypatch, suffix):
    def interrupted(folder, *a, **kw):
        (folder / f"page_0001.{suffix}").write_bytes(b"partial")
        raise capture.CaptureError("communication lost")

    monkeypatch.setattr(capture, "scan_pages", interrupted)
    with pytest.raises(capture.CaptureError, match="communication lost.*kept"):
        capture.scan_into_library(tmp_path, "Box", operator_confirmed=True, device=DEVICE)
    saved, = app.list_failed_scans(tmp_path)
    assert saved["pages"] == 1
    folder = tmp_path / capture.FAILED_SCANS_DIR / saved["name"]
    with pytest.raises(capture.CaptureError):
        capture.import_folder(folder, tmp_path, "Box")
    assert (folder / f"page_0001.{suffix}").read_bytes() == b"partial"


def test_discard_is_scoped_to_its_own_saved_load(tmp_path):
    root = tmp_path / capture.FAILED_SCANS_DIR
    hidden = root / ".unrelated/notes"
    hidden.parent.mkdir(parents=True)
    hidden.write_text("keep")
    pages(root / "Stack-20261228-100000")
    capture.discard_saved_scan(tmp_path, root / "Stack-20261228-100000")
    assert hidden.read_text() == "keep"


def test_one_request_is_reserved_only_once_across_concurrent_callers(tmp_path):
    def reserve(_):
        try:
            scanner_evidence.reserve_request(tmp_path, "same-key", {})
        except capture.CaptureError as error:
            assert "already requested" in str(error)
            return False
        return True
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert sum(workers.map(reserve, range(12))) == 1


def test_stale_replay_is_rejected_before_discovery_even_after_restart(tmp_path, monkeypatch):
    count = []

    def jam(folder, *a, **kw):
        count.append((kw["pilot_cards"], kw["operator_confirmed"]))
        raise capture.CaptureError("simulated jam")

    plugin = tmp_path / "mock-plugin"
    plugin.touch()
    monkeypatch.setattr(card_driver, "PLUGIN", plugin)
    monkeypatch.setattr(card_driver, "pilot_available", lambda: True)
    monkeypatch.setattr(capture, "list_scanners", lambda: [{"device": DEVICE, "preferred": True}])
    monkeypatch.setattr(capture, "scan_pages", jam)
    first = sync_api(tmp_path)
    with pytest.raises(capture.CaptureError, match="simulated jam"):
        first.scan(PILOT, pilot=True)
    first.close()
    monkeypatch.setattr(capture, "list_scanners", forbidden)
    other = sync_api(tmp_path)
    with pytest.raises(capture.CaptureError, match="already requested"):
        other.scan(PILOT | {"pilot_cards": 3}, pilot=True)
    assert count == [(1, True)]
    other.close()


@pytest.mark.parametrize("changed", [
    {"pilot_cards": True}, {"pilot_cards": 2}, {"pilot_cards": 20}, {"pilot_cards": 0},
    {"resolution": 300}, {"full_area": True}, {"single_sided": True}, {"loose_confirmed": 1},
    {"device": "other"}, {"protected": True}, {"request_id": ""}, {"card_speed": "slow"},
    {"pilot_cards": 3, "second_look": True},
])
def test_pilot_refuses_unsafe_requests_without_fallback(tmp_path, changed):
    api = sync_api(tmp_path)
    with pytest.raises(ApiError):
        api.scan(PILOT | changed, pilot=True)
    with pytest.raises(ApiError):
        api.scan(PILOT)
    assert not (tmp_path / ".scan_requests").exists()
    api.close()


@pytest.mark.parametrize("code,message", [(-9, ""), (7, ""), (5, "out of documents"),
                                          (7, "jammed\nDocument feeder out of documents")])
def test_bad_scanimage_exits_never_pass_as_normal_feeder_end(code, message):
    assert not capture._is_normal_feeder_end(code, message)
    assert capture._is_normal_feeder_end(7, "sane_start: Document feeder out of documents")


def test_pair_hold_survives_copied_catalogue_fields(tmp_path):
    api = sync_api(tmp_path)
    row, = capture.import_cards(capture.pair_scans(pages(tmp_path / "in")), tmp_path, "Box")
    cols, rows = app.read_catalogue(tmp_path)
    rows[0].update(capture_checks='[{"code":"pair"}]', corners_seen="4", back_corners_seen="4",
                   condition_grade="10", ai_grade="10")
    app.write_catalogue(tmp_path, cols, rows)
    assert not any(api.waiting(rows).values())
    assert not identify.needs_read(rows[0], redo=True)
    assert not app_cards.measured_row(tmp_path, rows[0])
    assert not app_cards.card_view(rows[0])["ai_grade"]
    with pytest.raises(ApiError):
        api.measure_card(row["card_id"])
    with pytest.raises(ApiError):
        rescan_center.prepare(tmp_path, {"second_look": True, "rescan_target": row["card_id"], "batch": "Box"})
    assert capture.pair_flagged(row | {"capture_checks": "{bad"})
    api.close()


def test_price_failure_survives_reopen_without_another_capture(tmp_path, monkeypatch):
    capture.import_cards(capture.pair_scans(pages(tmp_path / "in")), tmp_path, "Box", protected=True)
    cols, rows = app.read_catalogue(tmp_path)
    rows[0].update(year="1975", brand="TOPPS BASKETBALL", card_number="276", player="GERALD GOVAN",
                   card_code="1975-TOPPS-BASKETBALL-276")
    app.write_catalogue(tmp_path, cols, rows)
    app_settings.save_settings(tmp_path, {"auto": True, "notify": False})
    api = sync_api(tmp_path)
    monkeypatch.setattr(app, "PIPELINE_RETRY_SECONDS", 10)

    def fail(*a, **kw):
        raise prices.PriceError("test failure")

    monkeypatch.setattr(prices, "price_library", fail)
    assert "pending" in api._work_through(Job("price", False))
    assert api.queue_state()["waiting"]["price"] == 1 and api._retry_at is not None
    api.close()
    fresh = sync_api(tmp_path)
    assert fresh.queue_state()["waiting"]["price"] == 1
    calls = []
    monkeypatch.setattr(prices, "price_library", lambda *a, **kw: calls.append(kw) or (1, 1))
    assert "prices found" in fresh._work_through(Job("price", False))
    assert len(calls) == 1 and "redo" not in calls[0] and fresh.queue_state()["state"] == "idle"
    fresh.close()


def test_matching_identity_and_selected_target_do_not_prove_a_physical_copy(tmp_path):
    # Simulate two separately acquired copies whose *working* JPEGs even happen to be identical.
    inputs = pages(tmp_path / "in")
    first, = capture.import_cards(capture.pair_scans(inputs), tmp_path, "Box")
    second, = capture.import_folder(inputs[0].parent, tmp_path, "Box",
                                    rescan={"second_look": "yes", "rescan_target": first["card_id"]})
    cols, rows = app.read_catalogue(tmp_path)
    for row in rows:
        row.update(year="1975", brand="TOPPS BASKETBALL", card_number="276", player="GERALD GOVAN",
                   card_code=identify.card_code("1975", "TOPPS BASKETBALL", "276", "GERALD GOVAN"))
    app.write_catalogue(tmp_path, cols, rows)
    api = sync_api(tmp_path)
    rescan_center.join(api, Job("join", False))
    kept, held = app.read_catalogue(tmp_path)[1]
    assert not kept.get("measurement_revision") and not kept.get("corners_seen")
    assert duplicates.pending(held) and held["duplicate"] != duplicates.RESCAN
    assert "physical" in held["rescan_reason"]
    rescan_center.resolve(api, {"card_id": second["card_id"], "decision": "separate", "stamp": held["scanned_at"]})
    assert sum(map(duplicates.original, app.read_catalogue(tmp_path)[1])) == 2
    api.close()


@pytest.mark.parametrize("fault", ["archive", "original", "late_page", "partial", "working", "manifest"])
def test_files_changed_while_review_was_open_are_not_published_or_discarded(tmp_path, monkeypatch, fault):
    incoming = []

    def feeder(folder, *a, **kw):
        incoming.append(folder)
        return pages(folder)

    def changed(loaded, swaps, mispaired):
        page = loaded[0][0]
        if fault == "archive":
            page.source.unlink()
        elif fault == "original":
            (incoming[0] / page.source.name).write_bytes(b"changed in the spool")
        elif fault == "working":
            page.path.write_bytes(b"changed crop")
        elif fault == "manifest":
            (page.source.parent / "manifest.json").write_text("{}")
        else:
            name = "page_0003.tif" if fault == "late_page" else "page_0003.jpg.part"
            (incoming[0] / name).write_bytes(b"additional data")
        return {}

    monkeypatch.setattr(capture, "scan_pages", feeder)
    with pytest.raises(capture.CaptureError):
        capture.scan_into_library(tmp_path, "Stack", operator_confirmed=True, device=DEVICE, on_check=changed)
    assert not app.read_catalogue(tmp_path)[1] and incoming[0].is_dir()
    assert (incoming[0] / "page_0001.tif").is_file() and (incoming[0] / "page_0002.tif").is_file()


@pytest.mark.parametrize("folder", ["originals", "failed_scans", "images", ".scan_requests"])
def test_no_feed_if_the_library_output_was_redirected(tmp_path, folder):
    outside, library = tmp_path / "elsewhere", tmp_path / "library"
    outside.mkdir()
    library.mkdir()
    (library / folder).symlink_to(outside, target_is_directory=True)
    with pytest.raises(capture.CaptureError, match="outside"):
        capture.scan_into_library(library, "Stack", operator_confirmed=True, device=DEVICE)
    assert not list(outside.iterdir())


@pytest.mark.parametrize("template", ["page_{:04d}.TIF", "page_{:04d}.tiff", "page-{:04d}.tif", "scan{:03d}.tif"])
def test_saved_scan_must_have_canonical_consecutive_page_numbers(tmp_path, template):
    source = tmp_path / capture.FAILED_SCANS_DIR / "Stack-20261228-100000"
    for path, n in zip(pages(source), (1, 4), strict=True):
        path.rename(source / template.format(n))
    with pytest.raises(capture.CaptureError):
        capture.import_folder(source, tmp_path, "Stack")
    assert len(list(source.iterdir())) == 2 and not app.read_catalogue(tmp_path)[1]


def test_recovery_after_abrupt_exit_reuses_the_original_position(tmp_path):
    """The child dies after installing the working JPEGs, with no Python cleanup or finally."""
    import subprocess
    import sys
    from pathlib import Path

    source, library = tmp_path / "source", tmp_path / "library"
    pages(source)
    script = """
import os, sys, shutil
from pathlib import Path
from card_grading import capture
def stub(folder, *a, **kw):
    for page in Path(sys.argv[1]).glob("*.tif"):
        shutil.copyfile(page, folder / page.name)
    return sorted(folder.glob("*.tif"))
def interrupted(*a, **kw):
    os._exit(83)
capture.scan_pages = stub
capture.write_catalogue = interrupted
capture.scan_into_library(Path(sys.argv[2]), "Stack", device="offline-stub", operator_confirmed=True)
"""
    done = subprocess.run([sys.executable, "-B", "-c", script, str(source), str(library)], timeout=25)
    assert done.returncode == 83
    folder, = (library / capture.FAILED_SCANS_DIR).iterdir()
    staged = set((library / "images").rglob("*.jpg"))
    assert len(staged) == 2 and len(list(library.rglob("*.media.json"))) == 1
    row, = capture.import_folder(folder, library, "Stack")
    assert row["card_id"] == "Stack-0001"
    assert set((library / "images").rglob("*.jpg")) == staged and not list(library.rglob("*.media.json"))
    for moved in (tmp_path / "external", folder.with_name("Other-20261229-111111-111111")):
        shutil.copytree(folder, moved)
        assert not capture.import_folder(moved, library, "Other")
    assert not capture.import_folder(Path(library / row["front_original"]).parent, library, "Other")
    assert len(app.read_catalogue(library)[1]) == 1


def test_pilot_request_stays_with_an_interrupted_pair(tmp_path, monkeypatch):
    def stop(folder, *a, **kwargs):
        pages(folder)
        raise capture.CaptureError("transfer lost")
    monkeypatch.setattr(capture, "scan_pages", stop)
    with pytest.raises(capture.CaptureError, match="transfer lost"):
        capture.scan_into_library(tmp_path, "Stack", device=DEVICE, resolution=600, pilot_cards=3,
                                  operator_confirmed=True)
    folder, = (tmp_path / capture.FAILED_SCANS_DIR).iterdir()
    assert scanner_evidence.read_object(folder / "request.json")["card_count"] == 3
    external = tmp_path / "elsewhere"
    shutil.copytree(folder, external)
    (tmp_path / capture.FAILED_META_FILE).unlink()
    for source in (external, folder):
        with pytest.raises(capture.CaptureError, match="settings|count|pages"):
            capture.import_folder(source, tmp_path, "Stack")
    assert not app.read_catalogue(tmp_path)[1]


def test_both_sides_are_identical_is_a_persistent_repair_hold(tmp_path, monkeypatch):
    def same(folder, *a, **kw):
        first, second = pages(folder)
        shutil.copyfile(first, second)
        return [first, second]
    monkeypatch.setattr(capture, "scan_pages", same)
    capture.scan_into_library(tmp_path, "Stack", operator_confirmed=True, device=DEVICE)
    row, = app.read_catalogue(tmp_path)[1]
    assert capture.pair_flagged(row) and app_cards.needs_look(row)
    assert not identify.needs_read(row) and not app_cards.measured_row(tmp_path, row)


@pytest.mark.parametrize("size", [12, 15, 30])
def test_conventional_transport_never_drops_partial_or_extra_rgb_rows(size):
    from card_grading import sane_client
    params = sane_client._SaneParameters(format=sane_client.SANE_FRAME_RGB, pixels_per_line=2, bytes_per_line=6,
                                         lines=3, depth=8)
    with pytest.raises(RuntimeError, match="Unexpected SANE page length"):
        sane_client._frame_to_image(params, bytes(size))
    assert sane_client._frame_to_image(params, bytes(18)).size == (2, 3)


def test_each_physical_entry_requires_an_explicit_confirmation(tmp_path, monkeypatch):
    from card_grading import sane_client
    monkeypatch.setattr(capture, "find_scanner", forbidden)
    monkeypatch.setattr(capture, "list_scanners", forbidden)
    monkeypatch.setattr(capture.subprocess, "Popen", forbidden)
    monkeypatch.setattr(sane_client, "_load_libsane", forbidden)
    with pytest.raises(SystemExit):
        capture.main(["--library", str(tmp_path), "--batch", "Box"])
    with pytest.raises(SystemExit):
        sane_client.main(["scan", "--device", DEVICE, "--output-dir", str(tmp_path)])
    for invalid in (False, None, 1, "true"):
        with pytest.raises(capture.CaptureError, match="Confirm"):
            SCAN_ENTRY(tmp_path, operator_confirmed=invalid)
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("late", [False, True])
def test_second_look_target_becoming_protected_stops_before_feed(tmp_path, monkeypatch, late):
    original, = capture.import_folder(pages(tmp_path / "source")[0].parent, tmp_path, "Stack")
    api = sync_api(tmp_path)
    plugin = tmp_path / "stub"
    plugin.touch()
    monkeypatch.setattr(card_driver, "PLUGIN", plugin)
    monkeypatch.setattr(card_driver, "pilot_available", lambda: True)

    def change():
        api.update_card(original["card_id"], {"protection": "manual"})

    def discover():
        if not late:
            change()
        return [{"device": DEVICE, "preferred": True}]

    real = scanner_evidence.atomic_json

    def save(path, payload):
        real(path, payload)
        if late and path.name == "request.json":
            change()

    monkeypatch.setattr(capture, "list_scanners", discover)
    monkeypatch.setattr(scanner_evidence, "atomic_json", save)
    with pytest.raises(ApiError, match="protected"):
        api.scan(PILOT | {"rescan_target": original["card_id"], "second_look": True}, pilot=True)
    assert not app.list_failed_scans(tmp_path)
    api.close()


@pytest.mark.parametrize("second", [False, True])
def test_interrupted_distinct_confirmed_request_keeps_its_own_acquisition(tmp_path, monkeypatch, second):
    monkeypatch.setattr(capture, "scan_pages", pages)
    first, = capture.scan_into_library(tmp_path, "Box", device=DEVICE, request_id="load-a-01", operator_confirmed=True)
    options = {"second_look": "yes", "rescan_target": first["card_id"]} if second else None

    def cancel(*a):
        raise capture.ReviewStopped("Keep for later")

    with pytest.raises(capture.ReviewStopped):
        capture.scan_into_library(tmp_path, "Box", device=DEVICE, request_id="load-b-01", operator_confirmed=True,
                                  on_check=cancel, rescan=options)
    saved, = app.list_failed_scans(tmp_path)
    monkeypatch.setattr(capture, "scan_pages", forbidden)
    api = sync_api(tmp_path)
    message = api.retry_failed_scan({"name": saved["name"]})
    if second:
        assert saved["rescan_target"] == first["card_id"]
        assert message.startswith("1 rescan saved for Box") and "card added" not in message
    else:
        assert "rescan_target" not in saved and message.startswith("1 card added to Box")
    original, new = app.read_catalogue(tmp_path)[1]
    assert original["source_digest"] == new["source_digest"] and original["load_id"] != new["load_id"]
    assert new["card_id"] == "Box-0002" and (new.get("rescan_target") or "") == (first["card_id"] if second else "")
    assert not app.list_failed_scans(tmp_path)
    assert len(list((tmp_path / scanner_evidence.ARCHIVES).glob("*/manifest.json"))) == 2
    api.close()


@pytest.mark.parametrize("target", ["Box-0001", "Box-0002"])
def test_saved_second_look_checks_the_original_target_before_adding(tmp_path, monkeypatch, target):
    stack = iter((1, 2, 2))

    def feed(folder, *args, **kwargs):
        copy = next(stack)
        for i, path in enumerate(pages(folder)):
            with Image.open(path) as saved:
                page = saved.copy()   # Pillow 13.1 reads the tags of an open TIFF late: never save over it
            art = Image.frombytes("RGB", (14, 18), random.Random(10 * copy + i).randbytes(14 * 18 * 3))
            page.paste(art.resize((550, 820), Image.Resampling.NEAREST), (100, 110))
            page.save(path, dpi=(300, 300))
        return sorted(folder.glob("*.tif"))

    def stop(*args):
        raise capture.ReviewStopped("Keep the selected copy for review")

    def keep(name, work, **kwargs):
        job = Job(name, **kwargs)
        job.keep_load.set()
        return work(job)

    monkeypatch.setattr(capture, "scan_pages", feed)
    for _ in range(2):
        capture.scan_into_library(tmp_path, "Box", device=DEVICE, operator_confirmed=True)
    # The saved pair is always copy 2. Only its originally selected target changes.
    with pytest.raises(capture.ReviewStopped):
        capture.scan_into_library(tmp_path, "Box", device=DEVICE, operator_confirmed=True,
                                  on_check=stop, rescan={"second_look": "yes", "rescan_target": target})
    saved, = app.list_failed_scans(tmp_path)
    monkeypatch.setattr(capture, "scan_pages", forbidden)
    api = app.CardApp(tmp_path, "", "")
    api.start = keep
    try:
        api.retry_failed_scan({"name": saved["name"], "revision": saved["revision"], "check_before_add": True})
        retried = app.read_catalogue(tmp_path)[1][-1]
        assert retried["rescan_target"] == target and retried["second_look"] == "yes"
        assert capture.pair_flagged(retried) == (target != "Box-0002")
        assert not any(issue["code"] == "duplicate" for issue in capture_quality.recorded(retried))
    finally:
        api.close()


@pytest.mark.parametrize("fronts, protected", [(True, False), (False, True), (True, True)])
def test_restoring_an_archive_preserves_side_count_and_protection(tmp_path, fronts, protected):
    from card_grading import grader
    source = tmp_path / "scan"
    pages(source)
    original = capture.import_folder(source, tmp_path, "A", single_sided=fronts, protected=protected)
    archive = tmp_path / scanner_evidence.ARCHIVES / original[0]["load_id"]
    restored = capture.import_folder(archive, tmp_path / "new", "B")
    assert len(original) == len(restored) == (2 if fronts else 1)
    for row in restored:
        assert bool(row["back_file"]) is not fronts
        assert bool(row.get("protection")) is protected
        assert not grader.batch_eligible(row)
    if protected:
        with pytest.raises(capture.CaptureError, match="protected"):
            capture.import_folder(archive, tmp_path / "third", "C", rescan={"second_look": "yes"})


def test_unreadable_last_strip_does_not_publish_or_consume_the_spool(tmp_path):
    saved = tmp_path / capture.FAILED_SCANS_DIR / "Stack-20261228-100000"
    first, last = pages(saved)
    last.write_bytes(last.read_bytes()[:-3000])
    with pytest.raises(capture.CaptureError, match="Cannot read scanner page"):
        capture.import_folder(saved, tmp_path, "Stack")
    assert first.is_file() and last.is_file() and not app.read_catalogue(tmp_path)[1]


@pytest.mark.parametrize("degrees", [90, 180, 270])
def test_one_face_rotated_cannot_act_as_its_own_back(tmp_path, degrees):
    from card_grading import grader
    first, second = pages(tmp_path / "inputs")
    with Image.open(first) as image:
        image.paste((120, 144, 9), (50, 200, 200, 540))
        image.save(tmp_path / "copy.tif", dpi=(300, 300))
        image.rotate(degrees, expand=True).save(second, dpi=(300, 300))
    shutil.copyfile(tmp_path / "copy.tif", first)
    row, = capture.import_folder(first.parent, tmp_path, "Test")
    assert capture.pair_flagged(row) and not grader.batch_eligible(row)
    assert not app_cards.measured_row(tmp_path, row) and not identify.needs_read(row)


def test_known_pages_of_different_acquisitions_trigger_a_persistent_pair_hold(tmp_path):
    first = pages(tmp_path / "first")
    other = pages(tmp_path / "other")
    for i, path in enumerate(other):
        Image.new("RGB", (750, 1050), (121 + 45 * i, 52, 29)).save(path, dpi=(300, 300))
    for paths in (first, other):
        capture.import_folder(paths[0].parent, tmp_path, "Stack")
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    for path in (first[0], other[1]):
        shutil.copyfile(path, mixed / path.name)
    suspect, = capture.import_folder(mixed, tmp_path, "Stack")
    assert capture.pair_flagged(suspect) and "different saved pairs" in suspect["note"]
    assert not app_cards.measured_row(tmp_path, suspect)


def test_lossy_working_crops_do_not_identify_an_exact_source_replay(tmp_path):
    def load(name, edit):
        paths = pages(tmp_path / name)
        for i, path in enumerate(paths):
            with Image.open(path) as original:
                image = original.copy()
            if edit:
                pixel = image.getpixel((60, 66))
                image.putpixel((60, 66), (pixel[0] ^ 1, *pixel[1:]))
            image.save(path.with_name("card_" + ("front" if i == 0 else "back") + ".tif"), dpi=(300, 300))
            path.unlink()
        return capture.import_folder(paths[0].parent, tmp_path, "Box")[0]
    a, b = load("first", False), load("second", True)
    for side in ("front", "back"):
        assert a[side + "_input_sha256"] != b[side + "_input_sha256"]
        assert (tmp_path / a[side + "_file"]).read_bytes() == (tmp_path / b[side + "_file"]).read_bytes()
    assert not rescan_center._exact_replay(tmp_path, a, b)


@pytest.mark.parametrize("fault", ["corrupt", "missing", "other side"])
def test_retry_after_publication_never_discards_a_load_with_damaged_crops(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(capture, "scan_pages", pages)

    def leave_spool(*args):
        raise OSError("simulated failure after commit")

    with monkeypatch.context() as patch:
        patch.setattr(capture, "retire_saved_scan", leave_spool)
        with pytest.raises(capture.CaptureError, match="added"):
            capture.scan_into_library(tmp_path, "Box", device=DEVICE, operator_confirmed=True)
    row, = app.read_catalogue(tmp_path)[1]
    path = tmp_path / row["front_file"]
    if fault == "missing":
        path.unlink()
    elif fault == "other side":
        path.write_bytes((tmp_path / row["back_file"]).read_bytes())
    else:
        path.write_bytes(b"corrupted")
    folder, = app.list_failed_scans(tmp_path)
    api = sync_api(tmp_path)
    with pytest.raises(capture.CaptureError, match="crop"):
        api.retry_failed_scan({"name": folder["name"]})
    assert app.list_failed_scans(tmp_path) and len(app.read_catalogue(tmp_path)[1]) == 1
    assert capture.archived_source(tmp_path, row, "front") is not None
    api.close()


def test_working_hashes_follow_only_legitimate_rotations_and_swap_then_undo(tmp_path):
    folder, lib = tmp_path / "source", tmp_path / "library"
    companion_pages(folder)
    row, = capture.import_folder(folder, lib, "Stack")
    cid = row["card_id"]
    api = sync_api(lib)
    try:
        def current():
            saved, = app.read_catalogue(lib)[1]
            assert app_cards.intact_sources(lib, saved)
            for side in ("front", "back"):
                assert saved[side + "_crop_sha256"] == scanner_evidence.digest(lib / saved[side + "_file"])
            return saved

        before = current()
        first = api.rotate_card(cid, "back", 90)
        rotated = current()
        assert rotated["back_crop_sha256"] != before["back_crop_sha256"]
        assert rotated["front_crop_sha256"] == before["front_crop_sha256"]
        second = api.swap_card(cid)
        swapped = current()
        assert swapped["front_crop_sha256"] == rotated["back_crop_sha256"]
        assert swapped["front_original"] == before["back_original"]
        assert capture.import_folder(folder, lib, "Copy") == []
        activity.undo(api, {"id": second["activity_id"]})
        assert current()["back_crop_sha256"] == rotated["back_crop_sha256"]
        activity.undo(api, {"id": first["activity_id"]})
        assert current()["back_crop_sha256"] == before["back_crop_sha256"]
        assert not app_cards.intact_sources(lib, before | {"back_crop_sha256": ""})
        assert not app_cards.intact_sources(lib, before | {"back_file": before["front_file"]})
        assert not app_cards.intact_sources(lib, before | {"back_original": before["front_original"]})
        front = lib / before["front_file"]
        back = lib / before["back_file"]
        saved = back.read_bytes()
        back.write_bytes(front.read_bytes())
        assert not app_cards.intact_sources(lib, before)
        assert app_cards.measured_row(lib, before) == {"backing_sites": "missing"}
        with pytest.raises(ApiError):
            api.rotate_card(cid, "back", 180)
        with pytest.raises(ApiError):
            api.swap_card(cid)
        assert back.read_bytes() == front.read_bytes()
        back.write_bytes(saved)
        current()
        assert not any(k.endswith("_sha256") for k in app_cards.card_view(before))
    finally:
        api.close()


def test_original_media_cache_rejects_same_length_edits_and_replaced_manifest(tmp_path):
    import os

    folder, lib = tmp_path / "source", tmp_path / "library"
    companion_pages(folder)
    row, = capture.import_folder(folder, lib, "Stack")
    assert app_cards.intact_sources(lib, row)
    source = lib / row["back_original"]
    for path in (source, source.with_suffix(".jpg"), lib / row["front_file"], source.parent / "manifest.json"):
        stamp = path.stat()
        expected = path.read_bytes()
        path.write_bytes(expected[:-1] + bytes([expected[-1] ^ 1]))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert not app_cards.intact_sources(lib, row)
        path.write_bytes(expected)
        assert app_cards.intact_sources(lib, row)
    manifest = source.parent / "manifest.json"
    data = scanner_evidence.read_object(manifest)
    source.write_bytes(b"other")
    data["files"][source.name] = scanner_evidence.digest(source)
    scanner_evidence.atomic_json(manifest, data)
    assert not app_cards.intact_sources(lib, row | {"back_input_sha256": data["files"][source.name]})


@pytest.mark.parametrize("earlier", [False, True])
@pytest.mark.parametrize("conflict", [False, True])
def test_shared_numbered_face_with_another_partner_holds_only_the_affected_pairs(tmp_path, earlier, conflict):
    source, lib = tmp_path / "source", tmp_path / "library"
    a, b = pages(source)
    if earlier:
        prior, = capture.import_folder(source, lib, "Prior")
        assert not capture.pair_flagged(prior)
        source = tmp_path / "more"
        source.mkdir()
    offset = 0 if earlier else 2
    for n, data in enumerate([a, b, a, b], 1 + offset):
        target = source / f"page_{n:04d}.tif"
        if (n == offset + 2 and conflict) or n > offset + 2:
            with Image.open(data) as image:
                image.paste((60, 90, 220), (20 * n, 130, 340, 226))
                image.save(target, dpi=(300, 300))
        else:
            shutil.copyfile(data, target)
    added = capture.import_folder(source, lib, "Stack")
    assert len(added) == (2 if earlier else 3)
    assert [capture.pair_flagged(r) for r in added] == [conflict] * (len(added) - 1) + [False]
    assert all(app_cards.intact_sources(lib, row) for row in added)
    if conflict:
        for row in added[:-1]:
            assert capture.REUSED_PAGE in row["note"]
            assert not identify.needs_read(row, redo=True)
            assert not app_cards.measured_row(lib, row)


@pytest.mark.parametrize("options", [
    {}, {"loose_confirmed": True}, {"request_id": "stub-fresh-key"},
    {"request_id": "stub-fresh-key", "loose_confirmed": 1},
    {"request_id": "stub-fresh-key", "loose_confirmed": "yes"},
    {"upload_id": "camera-image-id", "loose_confirmed": True},
    {"request_id": "stub-fresh-key", "loose_confirmed": True, "protected": True},
])
def test_no_unconfirmed_scan_or_calibration_reaches_discovery_or_a_spool(tmp_path, options):
    api = sync_api(tmp_path)
    try:
        assert api.ping()["feeder_confirmation"] is True
        with pytest.raises(ApiError):
            api.scan({"batch": "Stack"} | options)
        with pytest.raises(ApiError):
            api.calibrate({"profile": "300-card", "edge": "A"} | options)
        assert not (tmp_path / ".scan_requests").exists()
        assert not (tmp_path / capture.FAILED_SCANS_DIR).exists()
    finally:
        api.close()


@pytest.mark.parametrize("confirmation", [None, False, 1, "true"])
def test_lower_level_consent_is_never_implied(tmp_path, confirmation):
    from card_grading import calibration

    kw = {} if confirmation is None else {"operator_confirmed": confirmation}
    with pytest.raises(capture.CaptureError, match="Confirm a fresh load"):
        capture.scan_into_library(tmp_path, "Stack", device=DEVICE, **kw)
    with pytest.raises(capture.CaptureError, match="Confirm a fresh load"):
        calibration.scan_pass(tmp_path, "new", "300-card", "A", DEVICE, **kw)
    assert not list(tmp_path.iterdir())


def test_lost_response_consumes_consent_even_before_discovery_finishes(tmp_path, monkeypatch):
    attempts = []

    def unplugged(*_):
        attempts.append(True)
        raise capture.CaptureError("connection lost")

    monkeypatch.setattr(capture, "find_scanner", unplugged)
    api = sync_api(tmp_path)
    options = {"request_id": "single-confirmation", "loose_confirmed": True}
    with pytest.raises(capture.CaptureError, match="connection lost"):
        api.scan(options | {"batch": "Stack"})
    api.close()
    api = sync_api(tmp_path)
    with pytest.raises(capture.CaptureError, match="already requested"):
        api.scan(options | {"batch": "Other"})
    with pytest.raises(capture.CaptureError, match="already requested"):
        api.calibrate(options | {"profile": "300-card", "edge": "A"})
    assert len(attempts) == 1
    api.close()
