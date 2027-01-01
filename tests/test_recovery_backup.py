"""Offline preservation of explicitly reconciled scans, including backups made before that review."""
import json
import shutil
from pathlib import Path

import pytest

from card_grading import backup, capture, recovery_archive
from card_grading import scanner_evidence as evidence
from card_grading.app_settings import list_failed_scans
from card_grading.recovery_archive import RECOVERIES, archive_recovery, read_recovery
from card_grading.recovery_source import inspect_pilot_source
from card_grading.scanner_guard import CaptureError
from test_recovery_archive import _decision, _write_altered
from test_recovery_inventory import _short_source, _snapshot
from test_recovery_inventory import images as images
from test_recovery_inventory import pilot as pilot


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Recovery backups use saved files only")

    for name in ("scan_into_library", "scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)


@pytest.fixture
def source(tmp_path, pilot):
    return inspect_pilot_source(tmp_path, **_short_source(tmp_path, pilot, fragment=True))


@pytest.fixture
def disk(tmp_path_factory):
    return tmp_path_factory.mktemp("backups")


def test_upgrade_an_older_backup_preserves_ordinary_images_and_the_original_queue(tmp_path, source, disk):
    other = tmp_path / RECOVERIES / "recoveries-0001_front.jpg"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"ordinary batch image")
    target = disk / tmp_path.name
    _, old_total = backup.back_up(tmp_path, disk)
    saved = _snapshot(target / capture.FAILED_SCANS_DIR)
    proof = archive_recovery(tmp_path, source, _decision(source))
    package = RECOVERIES / source.load_id
    count = len(list((tmp_path / package).iterdir()))
    assert backup.back_up(tmp_path, disk) == (count, old_total + count)
    assert read_recovery(target, source.load_id, expected_digest=proof.digest) == proof
    with pytest.raises(CaptureError):
        proof.verify_current(target)
    assert saved == _snapshot(target / capture.FAILED_SCANS_DIR)
    assert list_failed_scans(target) == list_failed_scans(tmp_path)
    assert (target / other.relative_to(tmp_path)).read_bytes() == other.read_bytes()
    current = _snapshot(target / package)
    assert backup.back_up(tmp_path, disk) == (0, old_total + count)
    assert current == _snapshot(target / package)


@pytest.mark.parametrize("other_review", [True, False])
def test_backup_never_replaces_a_decision_made_in_the_copy(tmp_path, source, disk, other_review):
    backup.back_up(tmp_path, disk)
    target = disk / tmp_path.name
    reopened = inspect_pilot_source(target, source.name, load_id=source.load_id)
    alternate = _decision(reopened)
    alternate["positions"][0]["front_page"] = 2
    old = archive_recovery(target, reopened, alternate)
    if other_review:
        new = archive_recovery(tmp_path, source, _decision(source))
        assert old.digest != new.digest
    before = _snapshot(target / RECOVERIES)
    with pytest.raises(backup.BackupError):
        backup.back_up(tmp_path, disk)
    assert before == _snapshot(target / RECOVERIES)
    assert old.verify_current(target) is None


@pytest.mark.parametrize("location", ["source", "backup"])
@pytest.mark.parametrize("fault", ["decision", "truncated", "fragment", "linked"])
def test_invalid_or_substituted_package_preserves_both_copies(tmp_path, source, disk, location, fault):
    proof = archive_recovery(tmp_path, source, _decision(source))
    backup.back_up(tmp_path, disk)
    target = disk / tmp_path.name
    changed, good = (tmp_path, target) if location == "source" else (target, tmp_path)
    root = changed / RECOVERIES / source.load_id
    if fault == "decision":
        record = evidence.read_object(root / "recovery.json")
        record["decision"]["positions"][0]["front_page"] = 2
        _write_altered(root / "recovery.json", json.dumps(record, sort_keys=True, separators=(",", ":")).encode())
        # Structurally valid in isolation, distinguishable by the previous copy's digest.
        assert read_recovery(changed, source.load_id).digest != proof.digest
    elif fault == "truncated":
        page = changed / proof.original(2, "jpg")
        _write_altered(page, page.read_bytes()[:-30])
    elif fault == "fragment":
        (root / "page_0005.part.evidence").unlink()
    else:
        relocated = root.rename(changed / "relocated")
        root.symlink_to(relocated, target_is_directory=True)
    with pytest.raises(CaptureError):
        read_recovery(changed, source.load_id, expected_digest=proof.digest)
    before = _snapshot(tmp_path / RECOVERIES), _snapshot(target / RECOVERIES)
    with pytest.raises(backup.BackupError):
        backup.back_up(tmp_path, disk)
    assert before == (_snapshot(tmp_path / RECOVERIES), _snapshot(target / RECOVERIES))
    assert read_recovery(good, source.load_id, expected_digest=proof.digest) == proof


@pytest.mark.parametrize("fault", ["disk", "bad_stage", "replaced", "other_owner", "lost_response"])
def test_interrupted_install_never_exposes_half_a_package_or_replaces_an_owner(tmp_path, source, disk,
                                                                             monkeypatch, fault):
    proof = archive_recovery(tmp_path, source, _decision(source))
    target = disk / tmp_path.name
    package = target / RECOVERIES / source.load_id
    copy, install = recovery_archive._copy, recovery_archive._install

    def copying(origin, dest, *, durable):
        copy(origin, dest, durable=durable)
        if not durable or origin.name != "page_0005.part.evidence":
            return
        if fault == "disk":
            raise OSError("disk full")
        if fault == "bad_stage":
            _write_altered(dest, b"damaged")
        if fault == "replaced":
            Path(shutil.copy2(origin, tmp_path / "replacement")).replace(origin)

    def installing(stage, folder):
        if fault == "other_owner":
            folder.mkdir()
        install(stage, folder)
        if fault == "lost_response":
            raise OSError("lost response")

    with monkeypatch.context() as patch, pytest.raises(backup.BackupError):
        patch.setattr(recovery_archive, "_copy", copying)
        patch.setattr(recovery_archive, "_install", installing)
        backup.back_up(tmp_path, disk)
    assert not list(package.parent.glob(".transfer-*"))
    assert read_recovery(tmp_path, proof.load_id, expected_digest=proof.digest) == proof
    if fault == "other_owner":
        assert package.is_dir() and not list(package.iterdir())
        return
    if fault == "lost_response":
        assert read_recovery(target, proof.load_id, expected_digest=proof.digest) == proof
    else:
        assert not package.exists()
    backup.back_up(tmp_path, disk)
    assert read_recovery(target, proof.load_id, expected_digest=proof.digest) == proof


@pytest.mark.parametrize("location", ["source", "backup"])
def test_replacement_during_backup_keeps_the_previous_saved_queue(tmp_path, source, disk, monkeypatch, location):
    proof = archive_recovery(tmp_path, source, _decision(source))
    target = disk / tmp_path.name
    backup.back_up(tmp_path, disk)
    before = _snapshot(target / capture.FAILED_SCANS_DIR)
    # A different unsealed fragment changes the staged queue, independently of the historical archive.
    part = tmp_path / capture.FAILED_SCANS_DIR / source.name / "page_0005.part"
    part.write_bytes(b"new fragment bytes")
    check = backup._verify_media

    def changed(library, rows, originals, **kwargs):
        check(library, rows, originals, **kwargs)
        if library == target:
            root = tmp_path if location == "source" else target
            original = root / proof.original(1, "jpg")
            Path(shutil.copy2(original, tmp_path / "another")).replace(original)

    with monkeypatch.context() as patch, pytest.raises(backup.BackupError, match="changed"):
        patch.setattr(backup, "_verify_media", changed)
        backup.back_up(tmp_path, disk)
    assert before == _snapshot(target / capture.FAILED_SCANS_DIR)
    assert read_recovery(target, proof.load_id, expected_digest=proof.digest) == proof
    backup.back_up(tmp_path, disk)
    assert (target / part.relative_to(tmp_path)).read_bytes() == part.read_bytes()
    assert read_recovery(target, proof.load_id, expected_digest=proof.digest) == proof
    with pytest.raises(CaptureError):
        proof.verify_current(tmp_path)


@pytest.mark.parametrize("fragment", [True, False])
def test_historical_evidence_grants_no_import_retake_or_removal_rights(tmp_path, pilot, fragment):
    folder, meta = pilot
    source = inspect_pilot_source(tmp_path, **_short_source(tmp_path, pilot, fragment=fragment))
    statuses = ("pair", "pair", "partial" if fragment else "missing")
    proof = archive_recovery(tmp_path, source, _decision(source, statuses))
    stored = _snapshot(folder), _snapshot(tmp_path / RECOVERIES)
    scan, = list_failed_scans(tmp_path)
    assert scan["review_load_id"] == source.load_id and "revision" not in scan
    for options in ({}, {"rescan": {"rescan_target": "Review-0001"}}, {"selection": proof.source_revision}):
        with pytest.raises(CaptureError):
            capture.import_folder(folder, tmp_path, "Review", **options)
        with pytest.raises(CaptureError):
            capture.import_folder(tmp_path / RECOVERIES / source.load_id, tmp_path, "Review", **options)
    with pytest.raises(CaptureError):
        capture.retire_saved_scan(tmp_path, folder, selection=proof.source_revision)
    with pytest.raises(CaptureError):
        capture.set_aside_saved_scan(tmp_path, folder, meta, proof.source_revision)
    assert stored == (_snapshot(folder), _snapshot(tmp_path / RECOVERIES))
    assert capture.read_catalogue(tmp_path / "cards.csv")[1] == []
    assert proof.verify_current(tmp_path) is None


def test_identical_bytes_replacing_a_page_make_the_original_review_stale(tmp_path, pilot, source):
    review = _decision(source)
    proof = archive_recovery(tmp_path, source, review)
    page = pilot[0] / "page_0001.jpg"
    Path(shutil.copy2(page, tmp_path / "copy")).replace(page)
    fresh = inspect_pilot_source(tmp_path, source.name, load_id=source.load_id)
    assert source.sealed == fresh.sealed and fresh != source
    for selection, answer in [(source, review), (fresh, review), (fresh, _decision(fresh))]:
        with pytest.raises(CaptureError):
            archive_recovery(tmp_path, selection, answer)
    assert read_recovery(tmp_path, source.load_id, expected_digest=proof.digest) == proof
    with pytest.raises(CaptureError):
        proof.verify_current(tmp_path)
