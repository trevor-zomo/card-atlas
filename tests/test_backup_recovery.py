"""Incremental backups preserve the last recoverable copy of a stopped load."""
import os

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import backup, capture  # noqa: E402
from card_grading import scanner_evidence as evidence  # noqa: E402


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Backup and recovery must use only the saved files")

    for name in ("scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)


def seed(lib, n=1):
    row = dict(card_id="Box-0001", batch="Box", position="1", scanned_at="2026-12-28T12:00:00",
               load_id=str(n) * 32, note="before")
    capture.write_catalogue(lib / "cards.csv", list(row), [row])


def saved(lib, n=1, *, interrupted=False):
    folder = lib / capture.FAILED_SCANS_DIR / f"Saved-20261228-120000-00000{n}"
    folder.mkdir(parents=True)
    (lib / ".scan_requests/loads").mkdir(parents=True)
    meta = evidence.start_acquisition(lib, folder, {
        "batch": "Saved", "spool": folder.name, "load_id": str(n + 2) * 32, "single_sided": False,
        "dpi": 300, "turned_sides": ["front"], "request_id": "acquire-test",
    })
    capture._save_failed_meta(lib, folder.name, meta)
    for i in (1, 2):
        image = Image.new("RGB", (190, 266), (80 * n, 70 * i, 120))
        image.save(folder / f"page_{i:04d}.tif", dpi=(300, 300))
    if not interrupted:
        evidence.record_transfer(lib, folder, meta, None)
    return folder


def paths(tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    return tmp_path / "a/library", tmp_path / "b/library", disk, disk / "library"


@pytest.mark.parametrize("has_catalogue", [False, True])
def test_set_aside_restore_and_incremental_backup_do_not_duplicate_transfers(tmp_path, has_catalogue):
    library, _, disk, target = paths(tmp_path)
    folder = saved(library)
    meta = capture._load_failed_meta(library, folder)
    initial = {p.name: p.read_bytes() for p in folder.iterdir()}
    if has_catalogue:
        seed(library)
    backup.back_up(library, disk)
    revision = evidence.saved_revision(library, folder, meta)
    capture.set_aside_saved_scan(library, folder, meta, revision)
    retained, = capture.set_aside_scans(library)
    assert retained["revision"] == revision
    backup.back_up(library, disk)
    assert capture.set_aside_scans(target) == [retained]
    assert not (target / folder.relative_to(library)).exists()
    assert capture.restore_saved_scan(library, retained["id"], revision) == folder.name
    backup.back_up(library, disk)
    assert capture.set_aside_scans(target) == []
    for root in (target, library):
        location = root / folder.relative_to(library)
        assert {p.name: p.read_bytes() for p in location.iterdir()} == initial
        assert capture._load_failed_meta(root, location) == meta
    assert capture.read_catalogue(library / "cards.csv")[1] == capture.read_catalogue(target / "cards.csv")[1]


@pytest.mark.parametrize("fault", ["receipt", "first", "truncated", "redirect"])
def test_damaged_set_aside_load_cannot_replace_last_recoverable_copy(tmp_path, fault):
    library, _, disk, target = paths(tmp_path)
    folder = saved(library)
    meta = capture._load_failed_meta(library, folder)
    revision = evidence.saved_revision(library, folder, meta)
    capture.set_aside_saved_scan(library, folder, meta, revision)
    retained, = capture.set_aside_scans(library)
    backup.back_up(library, disk)
    entry = library / capture.SET_ASIDE / retained["id"]
    page = entry / "pages/page_0001.tif"
    if fault == "receipt":
        (entry / "recovery.json").write_text("{}")
    elif fault == "first":
        page.write_bytes((entry / "pages/page_0002.tif").read_bytes())
    elif fault == "truncated":
        page.write_bytes(page.read_bytes()[:-30])
    else:
        page.unlink()
        page.symlink_to("page_0002.tif")
    with pytest.raises(capture.CaptureError):
        capture.restore_saved_scan(library, retained["id"], revision)
    with pytest.raises(backup.BackupError):
        backup.back_up(library, disk)
    assert capture.set_aside_scans(target) == [retained]
    assert capture.restore_saved_scan(target, retained["id"], revision) == folder.name
    assert evidence.saved_revision(target, target / folder.relative_to(library), meta) == revision


@pytest.mark.parametrize("fault", ["request", "intent", "marker", "metadata", "page", "crash", "renamed"])
@pytest.mark.parametrize("has_catalogue", [False, True])
def test_damaged_saved_load_cannot_replace_a_recoverable_backup(tmp_path, fault, has_catalogue):
    lib, _, disk, target = paths(tmp_path)
    if has_catalogue:
        seed(lib)
    source = saved(lib, interrupted=fault == "crash")
    backup.back_up(lib, disk)
    copy = target / source.relative_to(lib)
    if fault == "renamed":
        source = source.rename(source.with_name("moved"))
    if fault == "metadata":
        capture._save_failed_meta(lib, source.name, {"single_sided": True})
    else:
        damaged = {"request": next((lib / ".scan_requests").glob("*.json")),
                   "intent": next((lib / ".scan_requests/loads").glob("*.json")),
                   "marker": source / "acquisition.json"}.get(fault, source / "page_0002.tif")
        damaged.write_bytes(b"corrupt")
    with pytest.raises(backup.BackupError):
        backup.back_up(lib, disk)
    row, = capture.import_folder(copy, target, "Other")
    assert row["batch"] == "Saved" and row["load_id"] == "3" * 32 and row["back_file"]
    assert not capture.import_folder(copy, target, "Other")


@pytest.mark.parametrize("fault", ["no_catalogue", "missing_marker", "malformed_marker", "shared_catalogue"])
def test_same_name_cannot_replace_an_independent_saved_load(tmp_path, fault):
    lib, other, disk, target = paths(tmp_path)
    if fault == "shared_catalogue":
        seed(lib)
        seed(other)
    source = saved(lib)
    saved(other, 2)
    backup.back_up(lib, disk)
    original = target / source.relative_to(lib)
    if fault == "no_catalogue":
        (target / "cards.csv").unlink()
        (target / "cards.db").unlink()
    elif fault == "missing_marker":
        (original / "acquisition.json").unlink()
    elif fault == "malformed_marker":
        (original / "acquisition.json").write_bytes(b"bad")
    before = {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()}
    with pytest.raises(backup.BackupError, match="another library"):
        backup.back_up(other, disk)
    assert {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()} == before


def test_distinct_load_ids_at_the_same_position_and_second_are_not_the_same_scan(tmp_path):
    lib, other, disk, target = paths(tmp_path)
    seed(lib)
    seed(other, 2)
    backup.back_up(lib, disk)
    with pytest.raises(backup.BackupError, match="another library"):
        backup.back_up(other, disk)
    assert capture.read_catalogue(target / "cards.csv")[1][0]["load_id"] == "1" * 32


@pytest.mark.parametrize("fault", ["same_size", "malformed"])
def test_backup_keeps_destination_spreadsheet_edits(tmp_path, fault):
    lib, _, disk, target = paths(tmp_path)
    seed(lib)
    backup.back_up(lib, disk)
    mirror = target / "cards.csv"
    stamp = mirror.stat()
    if fault == "same_size":
        mirror.write_bytes(mirror.read_bytes().replace(b"before", b"edited"))
        os.utime(mirror, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    else:
        mirror.write_bytes(b"unknown_column\nedited\n")
    with pytest.raises(backup.BackupError):
        backup.back_up(lib, disk)
    assert b"edited" in mirror.read_bytes()
