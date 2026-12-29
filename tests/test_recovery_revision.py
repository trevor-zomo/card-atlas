"""Ordinary saved-load actions cannot consume an interrupted bulk review."""
import shutil

import pytest

from card_grading import backup, capture
from card_grading import scanner_evidence as evidence
from card_grading.app_settings import list_failed_scans
from card_grading.recovery_source import inspect_pilot_source
from card_grading.scanner_guard import CaptureError
from test_recovery_inventory import _short_source, _snapshot
from test_recovery_inventory import images as images


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Saved files only")

    for name in ("scan_into_library", "scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)


@pytest.fixture
def app_pilot(tmp_path, images):
    folder = tmp_path / capture.FAILED_SCANS_DIR / "Review-20261228-120000-000001"
    shutil.copytree(images, folder)
    (tmp_path / ".scan_requests/loads").mkdir(parents=True)
    key = "app-reservation"
    evidence.reserve_request(tmp_path, key, {
        "batch": "Review", "kind": "ff680w", "pilot_cards": 3, "loose_confirmed": True,
        "full_area": False, "resolution": 600, "single_sided": False, "flip": True,
    })
    meta = evidence.start_acquisition(tmp_path, folder, {
        "batch": "Review", "spool": folder.name, "load_id": "a" * 32, "request_id": key,
        "pilot_cards": 3, "single_sided": False, "dpi": 600, "turned_sides": ["back"],
    })
    evidence.atomic_json(folder / "request.json", evidence.pilot_request(meta))
    capture._save_failed_meta(tmp_path, folder.name, meta)
    return folder, meta


def test_short_app_pilot_has_no_queue_authority_even_without_fragments(tmp_path, app_pilot):
    folder, meta = app_pilot
    source = inspect_pilot_source(tmp_path, **_short_source(tmp_path, app_pilot))
    old = evidence.saved_selection(folder.name, meta, dict(source.sealed))
    before = _snapshot(tmp_path)
    scan, = list_failed_scans(tmp_path)
    assert scan["missing"] == 2 and "revision" not in scan
    for original in ("", folder.name):
        with pytest.raises(CaptureError):
            evidence.saved_revision(tmp_path, folder, meta, original_name=original)
    with pytest.raises(CaptureError):
        capture.set_aside_saved_scan(tmp_path, folder, meta, old)
    assert _snapshot(tmp_path) == before
    assert capture.set_aside_scans(tmp_path) == []
    with pytest.raises(CaptureError):
        evidence.check_saved_pages(tmp_path, {dict(source.sealed)["page_0001.tif"]})


def test_old_retained_short_load_can_still_be_backed_up_and_restored_for_review(tmp_path, tmp_path_factory, app_pilot):
    folder, meta = app_pilot
    source = inspect_pilot_source(tmp_path, **_short_source(tmp_path, app_pilot))
    old = evidence.saved_selection(folder.name, meta, dict(source.sealed))
    entry = tmp_path / capture.SET_ASIDE / ("b" * 32)
    entry.mkdir(parents=True)
    evidence.atomic_json(entry / "recovery.json", {
        "version": 1, "name": folder.name, "revision": old, "settings": meta,
    })
    folder.rename(entry / "pages")
    capture._save_failed_meta(tmp_path, folder.name, None)
    disk = tmp_path_factory.mktemp("backup")
    backup.back_up(tmp_path, disk)
    for library in (tmp_path, disk / tmp_path.name):
        assert capture.restore_saved_scan(library, entry.name, old) == folder.name
        scan, = list_failed_scans(library)
        assert scan["missing"] == 2 and "revision" not in scan
        current = inspect_pilot_source(library, folder.name, load_id=meta["load_id"])
        assert current.sealed == source.sealed and current.expected_positions == 3


def test_complete_app_pilot_retains_ordinary_queue_actions(tmp_path, app_pilot):
    folder, meta = app_pilot
    evidence.record_transfer(tmp_path, folder, meta, sorted(folder.glob("*.tif")))
    revision = evidence.saved_revision(tmp_path, folder, meta)
    capture.set_aside_saved_scan(tmp_path, folder, meta, revision)
    retained, = capture.set_aside_scans(tmp_path)
    assert capture.restore_saved_scan(tmp_path, retained["id"], revision) == folder.name
    assert evidence.saved_revision(tmp_path, folder, meta) == revision
