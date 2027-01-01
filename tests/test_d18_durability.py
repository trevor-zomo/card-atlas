"""Recovery publication must survive interruption and historical catalogue reads."""
import contextlib
import sqlite3

import pytest

from card_grading import backup, capture, catalogue, import_publication, recovery_archive
from card_grading import recovery_reservations as reservations
from card_grading import scanner_evidence as evidence
from card_grading.scanner_guard import CaptureError
from test_recovery_archive import _decision
from test_recovery_inventory import _snapshot
from test_recovery_inventory import images as images
from test_recovery_inventory import offline as offline
from test_recovery_inventory import pilot as pilot
from test_recovery_reservations import disk as disk
from test_recovery_reservations import source as source


def test_orphan_recovery_keeps_page_ownership(tmp_path, source):
    recovery_archive.archive_recovery(tmp_path, source, _decision(source))
    assert reservations.records(tmp_path) == {}
    (tmp_path / capture.FAILED_SCANS_DIR).rename(tmp_path / "offline")
    with pytest.raises(CaptureError, match="overlap"):
        evidence.check_saved_pages(tmp_path, {dict(source.sealed)["page_0001.jpg"]})
    evidence.check_saved_pages(tmp_path, {"b" * 64})


def test_old_wal_catalogue_read_preserves_every_file(tmp_path):
    old = tmp_path / catalogue.CATALOGUE_DB_FILE
    with contextlib.closing(sqlite3.connect(old)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE cards(name)")
    before = _snapshot(tmp_path)
    assert reservations.records(tmp_path) == {}
    assert before == _snapshot(tmp_path)


def test_records_see_live_wal_commits(tmp_path, source):
    package = reservations.reserve(tmp_path, source, _decision(source))
    with contextlib.closing(sqlite3.connect(tmp_path / catalogue.CATALOGUE_DB_FILE)) as db:
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("DELETE FROM pilot_recoveries")
        assert reservations.records(tmp_path)[package.load_id].matches(package)
        db.commit()
        assert reservations.records(tmp_path) == {}


def test_unresolved_publication_in_backup_is_never_erased(tmp_path, disk):
    catalogue.write_catalogue(tmp_path / catalogue.CATALOGUE_FILE, ["card_id"], [])
    backup.back_up(tmp_path, disk)
    target = disk / tmp_path.name
    catalogue.begin_import(target, {"load_id": "c" * 32, "key": "e" * 32, "files": {}, "stamps": {}})
    original = evidence.digest(target / catalogue.CATALOGUE_DB_FILE)
    with pytest.raises(backup.BackupError):
        backup.back_up(tmp_path, disk)
    assert evidence.digest(target / catalogue.CATALOGUE_DB_FILE) == original


def _rows(package):
    return [{"card_id": f"Review-{i:04}", "batch": "Review", "load_id": package.load_id,
             "scanned_at": "2026-12-28T17:00:00", "recovery_position": str(i),
             "manifest_sha256": package.digest, "source_digest": package.source_revision}
            for i in range(1, 1 + len(package.page_pairs))]


def _publish(library, package):
    from card_grading.recovery_transfer import Reconciled

    rows = _rows(package)
    session = import_publication.ImportSession(library, "recovery", activity=True)
    with capture.catalogue_lock(library), import_publication.publishing(library, None, session) as actions:
        publish, flush, verify = actions
        image = library / "images/Review/Review-0001_front.jpg"
        image.parent.mkdir(parents=True, exist_ok=True)
        crop = library / ".draft"
        crop.write_bytes(b"working crop")
        rows[0].update(front_file=image.relative_to(library).as_posix(), front_crop_sha256=evidence.digest(crop))
        publish(crop, image, rows[0]["front_crop_sha256"])
        flush(rows)
        verify()
        Reconciled(library, package).commit(list(rows[0]), rows, rows)


@pytest.mark.parametrize("fault", ["lost", "stale", "csv", "corrupt"])
def test_publication_survives_catalogue_loss_after_card_removal(tmp_path, source, disk, fault):
    decision = _decision(source)
    package = reservations.reserve(tmp_path, source, decision)
    db = tmp_path / catalogue.CATALOGUE_DB_FILE
    snapshot = disk / "reserved.db"
    catalogue.backup_database(db, snapshot)
    _publish(tmp_path, package)
    assert reservations.records(tmp_path)[source.load_id].published
    catalogue.write_catalogue(tmp_path / catalogue.CATALOGUE_FILE, ["card_id"], [])
    if fault == "lost":
        catalogue.commit_review(tmp_path, lambda db: db.execute("DELETE FROM pilot_recoveries"))
    elif fault == "stale":
        snapshot.replace(db)
    elif fault == "csv":
        db.rename(disk / db.name)
    elif fault == "corrupt":
        db.write_bytes(b"broken")
    with pytest.raises(CaptureError):
        reservations.reserve(tmp_path, source, decision)


@pytest.mark.parametrize("cut", ["rollback", "mirror"])
@pytest.mark.usefixtures("csv_mirror")
def test_failed_commit_and_failed_csv_export_have_distinct_outcomes(tmp_path, source, monkeypatch, cut):
    decision = _decision(source)
    package = reservations.reserve(tmp_path, source, decision)

    def fail(*args, **kwargs):
        raise OSError(cut)

    with monkeypatch.context() as patch, pytest.raises(OSError, match=cut):
        patch.setattr(catalogue, "mark_import" if cut == "rollback" else "export_csv", fail)
        _publish(tmp_path, package)

    with capture.catalogue_lock(tmp_path):
        import_publication.recover_import(tmp_path)
    if cut == "rollback":
        assert not reservations.records(tmp_path)[source.load_id].published
        assert reservations.reserve(tmp_path, source, decision) == package
        _publish(tmp_path, package)
    assert len(capture.read_catalogue(tmp_path / catalogue.CATALOGUE_FILE)[1]) == 2
    assert reservations.records(tmp_path)[source.load_id].published
    with pytest.raises(CaptureError):
        reservations.reserve(tmp_path, source, decision)


def test_restored_pending_journal_cannot_undo_a_successful_publication(tmp_path, source, disk, monkeypatch):
    package = reservations.reserve(tmp_path, source, _decision(source))
    begin = catalogue.begin_import
    saved = disk / "pending.db"
    db = tmp_path / catalogue.CATALOGUE_DB_FILE

    def capture_pending(library, record):
        begin(library, record)
        catalogue.backup_database(db, saved)

    monkeypatch.setattr(catalogue, "begin_import", capture_pending)
    _publish(tmp_path, package)
    catalogue.write_catalogue(tmp_path / catalogue.CATALOGUE_FILE, ["card_id"], [])
    saved.replace(db)
    image = tmp_path / "images/Review/Review-0001_front.jpg"
    before = _snapshot(image.parent)
    with capture.catalogue_lock(tmp_path), pytest.raises(CaptureError):
        import_publication.recover_import(tmp_path)
    assert image.read_bytes() == b"working crop" and before == _snapshot(image.parent)
    assert catalogue.review_data(tmp_path, "SELECT slot FROM import_publications") == [("pending",)]
    with pytest.raises(CaptureError):
        reservations.reserve(tmp_path, source, _decision(source))


@pytest.mark.parametrize("damage", ["source", "target", "interrupted"])
def test_publication_guard_verified_during_incremental_backup(tmp_path, disk, source, monkeypatch, damage):
    package = reservations.reserve(tmp_path, source, _decision(source))
    backup.back_up(tmp_path, disk)
    target = disk / tmp_path.name
    _publish(tmp_path, package)
    catalogue.write_catalogue(tmp_path / catalogue.CATALOGUE_FILE, ["card_id"], [])
    if damage == "interrupted":
        copy = catalogue.backup_database

        def fail(*args, **kwargs):
            raise OSError("disk")

        with monkeypatch.context() as patch, pytest.raises(OSError, match="disk"):
            patch.setattr(catalogue, "backup_database", fail)
            backup.back_up(tmp_path, disk)
        assert catalogue.backup_database == copy
        assert not reservations.records(target)[source.load_id].published
    backup.back_up(tmp_path, disk)
    pin = reservations.records(tmp_path)[source.load_id]
    assert pin.published and reservations.records(target)[source.load_id] == pin
    reservations.check_outcome(target, source.load_id, pin)
    if damage != "interrupted":
        path = reservations._guard(target if damage == "target" else tmp_path, source.load_id)
        path.unlink()
        with pytest.raises(backup.BackupError):
            backup.back_up(tmp_path, disk)
        assert reservations.records(target)[source.load_id] == pin


@pytest.mark.parametrize("guard", [False, True])
def test_pending_media_before_commit_reconciles_only_with_a_known_outcome(tmp_path, source, guard):
    package = reservations.reserve(tmp_path, source, _decision(source))
    media = "images/Review/Review-0001_front.jpg"
    path = tmp_path / media
    path.parent.mkdir(parents=True)
    path.write_bytes(b"interrupted working image")
    record = {"load_id": source.load_id, "key": "f" * 32, "recovery": package.digest,
              "files": {media: evidence.digest(path)}, "stamps": {media: import_publication._identity(path)}}
    catalogue.begin_import(tmp_path, record)
    if guard:
        earlier = reservations.records(tmp_path)[source.load_id]
        possible = earlier.with_cards(tuple((row["card_id"], row["scanned_at"]) for row in _rows(package)))
        evidence.atomic_json(reservations._guard(tmp_path, source.load_id), reservations._outcome(possible))
        with capture.catalogue_lock(tmp_path), pytest.raises(CaptureError):
            import_publication.recover_import(tmp_path)
        assert path.read_bytes() == b"interrupted working image"
    else:
        with capture.catalogue_lock(tmp_path):
            import_publication.recover_import(tmp_path)
        assert not path.exists()
        assert reservations.reserve(tmp_path, source, _decision(source)) == package
