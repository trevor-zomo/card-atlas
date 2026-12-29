"""Restart and incremental backup checks using only disposable libraries and local guides."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import app, app_settings, backup, capture, prices, scanner_evidence  # noqa: E402
from card_grading.app_settings import Job  # noqa: E402


def forbidden(*args, **kwargs):
    pytest.fail("Recovery must not ask a device, discovery service or model for help")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("find_scanner", "list_scanners", "inspect_scanner", "scan_pages"):
        monkeypatch.setattr(capture, name, forbidden)
    for name in ("reader_state", "grader_state", "watch"):
        monkeypatch.setattr(app.CardApp, name, forbidden)


def open_library(library):
    api = app.CardApp(library, "", "")
    api.start = lambda name, work, writes_catalogue=True, **kw: work(Job(name, writes_catalogue, **kw))
    return api


def catalogue(library):
    row = dict(card_id="Box-0001", batch="Box", position="1", scanned_at="2026-12-28T12:00:00",
               year="1981", brand="FLEER", card_number="650", player="REGGIE JACKSON",
               card_code="1981-FLEER-650-JACKSON")
    app.write_catalogue(library, list(row), [row])
    app_settings.save_settings(library, {"auto": True, "notify": False})
    (library / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,source,as_of\n"
        "1981,FLEER,650,REGGIE JACKSON,2.50,local,2026-11-12\n"
        "1981,FLEER,57,NOLAN RYAN,9.00,local,2026-11-12\n")


@pytest.mark.parametrize("cut", ["identified", "pricing", "committed"])
def test_abrupt_exit_before_price_acknowledgement(tmp_path, cut):
    catalogue(tmp_path)
    script = """
import os, sys
from pathlib import Path
from card_grading import app, prices
from card_grading.app_settings import Job

api = app.CardApp(Path(sys.argv[1]), "", "")
def blocked(*a, **kw):
    raise AssertionError("Unexpected background operation")
api.reader_state = api.grader_state = api.start = api.watch = blocked
real_lookup = prices.price_library
def interrupted(*a, **kw):
    if sys.argv[2] == "committed":
        real_lookup(*a, **kw)
    os._exit(83)
if sys.argv[2] == "identified":
    def read(*args):
        columns, rows = app.read_catalogue(api.library)
        rows[0].update(card_number="57", player="NOLAN RYAN", card_code="1981-FLEER-57-RYAN")
        app.write_catalogue(api.library, columns, rows)
        os._exit(83)
    api._read = read
else:
    prices.price_library = interrupted
api._work_through(Job("price", False))
"""
    done = subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path), cut], timeout=20)
    assert done.returncode == 83
    api = open_library(tmp_path)
    state = api.queue_state()
    assert state["state"] == "waiting" and state["waiting"]["price"] == 1
    assert api._price_retry.is_file()
    api._try_again_in(0)
    api._go_on()
    assert app.read_catalogue(tmp_path)[1][0]["price_ungraded"] == ("9.00" if cut == "identified" else "2.50")
    assert not api._price_retry.exists() and api._retry_at is None
    api.close()
    reopened = open_library(tmp_path)
    assert reopened.queue_state()["state"] == "idle"
    reopened.start = forbidden
    reopened._try_again_in(0)
    reopened._go_on()
    reopened.close()


@pytest.mark.parametrize("brand, note", [("FLEER", prices.NOTE_NOT_LISTED), ("TOPPS", prices.NOTE_NO_GUIDE)])
def test_misses_are_complete_and_a_box_cannot_clear_another_lookup(tmp_path, monkeypatch, brand, note):
    catalogue(tmp_path)
    api = open_library(tmp_path)
    columns, rows = app.read_catalogue(tmp_path)
    rows[0].update(brand=brand, card_number="100", card_code=f"1981-{brand}-100-JACKSON")
    app.write_catalogue(tmp_path, columns, rows)
    with monkeypatch.context() as patch:
        def unavailable(*args, **kwargs):
            raise prices.PriceError("guide unavailable")
        patch.setattr(prices, "price_library", unavailable)
        with pytest.raises(prices.PriceError):
            api._check_and_price(Job("Box", False), "Box")
        assert not api._price_retry.exists()
        assert "pending" in api._work_through(Job("price", False))
    api.price_box({"batch": "Box"})
    assert api._price_retry.exists()
    assert "prices found for 0 of 1" in api._work_through(Job("retry", False))
    assert app.read_catalogue(tmp_path)[1][0]["price_note"] == note
    assert not api._price_retry.exists() and api.queue_state()["state"] == "idle"
    api.close()


def test_repeat_guide_failure_stops_the_timer_and_preserves_new_manual_edits(tmp_path, monkeypatch):
    catalogue(tmp_path)
    columns, rows = app.read_catalogue(tmp_path)
    rows.append(rows[0] | {"card_id": "Box-0002", "position": "2"})
    app.write_catalogue(tmp_path, columns, rows)
    monkeypatch.setattr(app, "PIPELINE_RETRY_SECONDS", 1)
    api = open_library(tmp_path)
    with monkeypatch.context() as patch:
        def unavailable(*args, **kwargs):
            raise OSError("offline guide")
        patch.setattr(prices, "price_library", unavailable)
        assert "pending" in api._work_through(Job("price", False))
        assert api._retry_at is not None
        api._try_again_in(0)
        api._go_on()
        assert api._retry_at is None and api._price_retry.exists()
    columns, rows = app.read_catalogue(tmp_path)
    rows[1].update(price_product=prices.BY_HAND, price_ungraded="88.75")
    rows[0].update(card_number="57", player="NOLAN RYAN", card_code="1981-FLEER-57-RYAN")
    app.write_catalogue(tmp_path, columns, rows)
    api.close()
    reopened = open_library(tmp_path)
    assert reopened.queue_state()["waiting"]["price"] == 1
    reopened._try_again_in(0)
    reopened._go_on()
    updated, manual = app.read_catalogue(tmp_path)[1]
    assert updated["price_ungraded"] == "9.00"
    assert (manual["price_product"], manual["price_ungraded"]) == (prices.BY_HAND, "88.75")
    assert reopened.queue_state()["state"] == "idle"
    reopened.close()


def test_paused_library_keeps_legacy_marker_until_a_full_manual_lookup(tmp_path):
    catalogue(tmp_path)
    (tmp_path / ".pending-prices").touch()
    app_settings.save_settings(tmp_path, {"auto": False, "notify": False})
    api = open_library(tmp_path)
    api._try_again_in(0)
    api._go_on()
    assert api.queue_state()["state"] == "paused" and api._price_retry.exists()
    assert not app.read_catalogue(tmp_path)[1][0]["price_ungraded"]
    api.prices({})
    assert not api._price_retry.exists() and api.queue_state()["state"] == "idle"
    assert app.read_catalogue(tmp_path)[1][0]["price_ungraded"] == "2.50"
    api.close()


def test_polling_an_offline_reader_does_not_keep_restarting_a_failed_guide(tmp_path, monkeypatch):
    catalogue(tmp_path)
    columns, rows = app.read_catalogue(tmp_path)
    rows.append({"card_id": "Box-0002", "batch": "Box", "position": "2"})
    app.write_catalogue(tmp_path, columns, rows)
    monkeypatch.setattr(app, "PIPELINE_RETRY_SECONDS", 1)
    api = open_library(tmp_path)
    api.reader_state = lambda **kw: {"reachable": False, "detail": "offline"}
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(kwargs)
        raise prices.PriceError("unavailable")

    monkeypatch.setattr(prices, "price_library", unavailable)
    api._work_through(Job("price", False))
    for _ in range(3):
        assert api._retry_at is not None
        api._try_again_in(0)
        api._go_on()
    assert len(calls) == 2 and api._price_retry.exists()
    assert api.queue_state()["waiting"]["read"] == 1
    api.close()


def files(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def pause_load(library, key, color, monkeypatch):
    def pages(folder, *args, **kwargs):
        for n, fill in enumerate((color, "#7a6f8f"), 1):
            page = Image.new("RGB", (750, 1050), "#fcfbfa")
            page.paste(fill, (60, 60, 690, 990))
            page.save(folder / f"page_{n:04d}.tif", dpi=(300, 300))
        return sorted(folder.glob("*.tif"))

    def pause(*args):
        raise capture.ReviewStopped("Keep the pages")

    receipt = scanner_evidence.reserve_request(library, key, {
        "kind": "scan", "batch": "Box", "resolution": 300, "single_sided": False})
    with monkeypatch.context() as patch, pytest.raises(capture.ReviewStopped):
        patch.setattr(capture, "scan_pages", pages)
        capture.scan_into_library(library, "Box", 300, "stub", operator_confirmed=True, request_id=key,
                                  reservation=receipt, on_check=pause)
    saved, = app.list_failed_scans(library)
    return Path(capture.FAILED_SCANS_DIR) / saved["name"]


def retry(library, saved):
    api = open_library(library)
    api._go_on = lambda: None
    api.retry_failed_scan({"name": saved.name})
    api.close()
    assert not app.list_failed_scans(library)


def test_incremental_backup_only_retries_the_outstanding_acquisition(tmp_path, monkeypatch):
    lib, disk = tmp_path / "library", tmp_path / "disk"
    disk.mkdir()
    catalogue(lib)
    first = pause_load(lib, "receipt-alpha", "#326dc2", monkeypatch)
    before, settings = files(lib / first), (lib / capture.FAILED_META_FILE).read_bytes()
    backup.back_up(lib, disk)
    restored = disk / lib.name
    retry(lib, first)
    second = pause_load(lib, "receipt-bravo", "#831928", monkeypatch)
    backup.back_up(lib, disk)

    assert app.list_failed_scans(restored) == app.list_failed_scans(lib)
    assert files(restored / second) == files(lib / second)
    assert (restored / capture.FAILED_META_FILE).read_bytes() == (lib / capture.FAILED_META_FILE).read_bytes()
    old, = (restored / "catalogues").glob("recovery-*")
    assert files(old / first) == before
    assert (old / capture.FAILED_META_FILE).read_bytes() == settings
    assert backup.back_up(lib, disk)[0] == 0
    retry(restored, second)
    assert len(app.read_catalogue(restored)[1]) == 3
    assert len(app.list_failed_scans(lib)) == 1
    assert files(old / first) == before


def test_replaced_and_retired_loads_preserve_unknown_receipts_and_partial_pages(tmp_path):
    lib, disk = tmp_path / "library", tmp_path / "disk"
    disk.mkdir()
    catalogue(lib)
    copy = disk / lib.name
    load = Path(capture.FAILED_SCANS_DIR) / "Box-20261228-122500"
    other = load.with_name("Box-20261228-132500")
    for key in (load, other):
        (lib / key).mkdir(parents=True)
        (lib / key / "page_0001.tif").write_bytes(b"old page")
        (lib / key / "page_0002.tif.tmp").write_bytes(b"partial page")
        (lib / key / "acquisition.json").write_bytes(b"opaque receipt")
        capture._save_failed_meta(lib, key.name, {"dpi": 300})
    (lib / prices.PENDING_FILE).touch()
    backup.back_up(lib, disk)
    old, meta = files(lib / load), (lib / capture.FAILED_META_FILE).read_bytes()
    assert files(copy / load) == old
    assert (copy / prices.PENDING_FILE).is_file()
    unchanged = (copy / other / "page_0001.tif").stat().st_ino
    (lib / load / "page_0001.tif").write_bytes(b"new page")
    (lib / load / "page_0002.tif.tmp").unlink()
    (lib / load / "acquisition.json").write_bytes(b"another receipt")
    capture._save_failed_meta(lib, load.name, {"dpi": 600})
    (lib / prices.PENDING_FILE).unlink()
    backup.back_up(lib, disk)
    archived, = (copy / "catalogues").glob("recovery-*")
    assert files(archived / load) == old and (archived / capture.FAILED_META_FILE).read_bytes() == meta
    assert files(copy / load) == files(lib / load) and not (copy / prices.PENDING_FILE).exists()
    assert (copy / other / "page_0001.tif").stat().st_ino == unchanged
    assert scanner_evidence.read_object(copy / capture.FAILED_META_FILE)[load.name] == {"dpi": 600}

    capture.discard_saved_scan(lib, lib / load)
    capture.discard_saved_scan(lib, lib / other)
    backup.back_up(lib, disk)
    assert not app.list_failed_scans(copy) and not (copy / capture.FAILED_META_FILE).exists()
    assert files(archived / load) == old
    assert backup.back_up(lib, disk)[0] == 0


@pytest.mark.parametrize("fault", ["catalogue", "settings", "page"])
def test_failed_backup_keeps_the_last_recoverable_queue(tmp_path, monkeypatch, fault):
    lib, disk = tmp_path / "library", tmp_path / "disk"
    disk.mkdir()
    catalogue(lib)
    copy = disk / lib.name
    load = Path(capture.FAILED_SCANS_DIR) / "Box-20261228-122500"
    (lib / load).mkdir(parents=True)
    (lib / load / "page_0001.tif").write_bytes(b"old page")
    capture._save_failed_meta(lib, load.name, {"dpi": 300})
    backup.back_up(lib, disk)
    old, meta = files(copy / load), (copy / capture.FAILED_META_FILE).read_bytes()
    (lib / load / "page_0001.tif").write_bytes(b"new page")
    capture._save_failed_meta(lib, load.name, {"dpi": 600})
    replace, copy2, copytree = os.replace, backup.shutil.copy2, backup.shutil.copytree

    def unplugged(source, target):
        if fault == "catalogue" and Path(target) == copy / "cards.db":
            raise OSError("backup disk disconnected")
        replace(source, target)

    def damage_receipt(source, target, **kwargs):
        result = copy2(source, target, **kwargs)
        if fault == "settings" and source == copy / capture.FAILED_META_FILE:
            Path(result).write_bytes(b"corrupt settings")
        return result

    def damage_load(source, target, *args, **kwargs):
        result = copytree(source, target, *args, **kwargs)
        if fault == "page":
            (Path(result) / "page_0001.tif").write_bytes(b"bad page")
        return result

    error = OSError if fault == "catalogue" else backup.BackupError
    message = {"catalogue": "disconnected", "settings": "verify", "page": "changed"}[fault]
    with monkeypatch.context() as patch, pytest.raises(error, match=message):
        patch.setattr(os, "replace", unplugged)
        patch.setattr(backup.shutil, "copy2", damage_receipt)
        patch.setattr(backup.shutil, "copytree", damage_load)
        backup.back_up(lib, disk)
    assert files(copy / load) == old and (copy / capture.FAILED_META_FILE).read_bytes() == meta
    backup.back_up(lib, disk)
    assert files(copy / load) == files(lib / load)
    assert capture._load_failed_meta(copy, copy / load) == {"dpi": 600}


def test_backup_excludes_a_running_load_and_its_settings_beside_a_saved_one(tmp_path):
    pytest.importorskip("fcntl")
    lib, disk = tmp_path / "library", tmp_path / "disk"
    disk.mkdir()
    catalogue(lib)
    saved = Path(capture.FAILED_SCANS_DIR) / "Box-20261228-100000"
    running = saved.with_name("Box-20261228-100100")
    for load in (saved, running):
        (lib / load).mkdir(parents=True)
        (lib / load / "page_0001.tif").write_bytes(b"page")
        capture._save_failed_meta(lib, load.name, {"dpi": 300})
    copy = disk / lib.name
    with capture._running_scan(lib / running):
        backup.back_up(lib, disk)
        assert not (copy / running).exists()
        assert scanner_evidence.read_object(copy / capture.FAILED_META_FILE) == {saved.name: {"dpi": 300}}
    with capture._running_scan(copy / saved), pytest.raises(backup.BackupError, match="running"):
        backup.back_up(lib, disk)
    assert not (copy / running).exists()
    backup.back_up(lib, disk)
    assert files(copy / running) == files(lib / running)
    assert (copy / capture.FAILED_META_FILE).read_bytes() == (lib / capture.FAILED_META_FILE).read_bytes()
