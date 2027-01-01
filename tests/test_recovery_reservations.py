"""Durable separation of recovery evidence, review and publication."""
import copy
import shutil
import sqlite3
from dataclasses import replace

import pytest

from card_grading import backup, capture, catalogue, recovery_archive
from card_grading import recovery_reservations as reservations
from card_grading import scanner_evidence as evidence
from card_grading.recovery_source import inspect_pilot_source
from card_grading.scanner_guard import CaptureError
from test_recovery_archive import _decision
from test_recovery_inventory import _short_source, _snapshot
from test_recovery_inventory import images as images
from test_recovery_inventory import offline as offline
from test_recovery_inventory import pilot as pilot


@pytest.fixture
def source(tmp_path, pilot):
    return inspect_pilot_source(tmp_path, **_short_source(tmp_path, pilot, fragment=True))


@pytest.fixture
def disk(tmp_path_factory):
    return tmp_path_factory.mktemp("safe")


def test_repeat_review_keeps_one_decision_no_cards_and_the_original_queue(tmp_path, source):
    spool = tmp_path / capture.FAILED_SCANS_DIR
    before = _snapshot(spool)
    decision = _decision(source)
    record = reservations.reserve(tmp_path, source, decision)
    assert record == reservations.reserve(tmp_path, source, copy.deepcopy(decision))
    pin, = reservations.records(tmp_path).values()
    assert pin.matches(record) and not pin.published and pin.requested == 3 and pin.pairs == 2
    assert len(pin.pages) == 8 and not capture.read_catalogue(tmp_path / catalogue.CATALOGUE_FILE)[1]
    assert _snapshot(spool) == before
    decision["positions"][0]["front_page"] = 2
    with pytest.raises(CaptureError):
        reservations.reserve(tmp_path, source, decision)
    assert reservations.records(tmp_path) == {pin.load_id: pin}
    assert _snapshot(spool) == before


def test_ordinary_page_import_stays_blocked_even_after_the_original_stop_folder_is_lost(tmp_path, source):
    reservations.reserve(tmp_path, source, _decision(source))
    # Retain the original bytes away from the active queue in this simulation.
    (tmp_path / capture.FAILED_SCANS_DIR).rename(tmp_path / "offline")
    for name, checksum in source.sealed:
        if evidence.PAGE.fullmatch(name):
            with pytest.raises(CaptureError, match="overlap"):
                evidence.check_saved_pages(tmp_path, {checksum})
    evidence.check_saved_pages(tmp_path, {"b" * 64})


@pytest.mark.parametrize("part", ["page_0005.part", "page_0006.tif.part"])
def test_unfinished_bytes_stay_reserved_without_becoming_an_original(tmp_path, pilot, disk, part):
    # A stopped write may be a fully decodable TIFF without a page receipt.
    folder, meta = pilot
    fragment = (folder / "page_0006.tif").rename(folder / part)
    if part.endswith("5.part"):
        (folder / "page_0006.jpg").unlink()
    for original in folder.glob("page_0005.*"):
        if original != fragment:
            original.unlink()
    driver = evidence.read_object(folder / "sane.json")
    evidence.atomic_json(folder / "sane.json", driver | {"pages": driver["pages"][:4]})
    evidence.record_transfer(tmp_path, folder, meta, None)
    selected = {"name": folder.name, "load_id": meta["load_id"]}
    sha = evidence.digest(fragment)
    with pytest.raises(CaptureError, match="saved feeder pass"):
        evidence.check_saved_pages(tmp_path, {sha})
    source = inspect_pilot_source(tmp_path, **selected)
    reservations.reserve(tmp_path, source, _decision(source))
    backup.back_up(tmp_path, disk)
    restored = disk / tmp_path.name
    (restored / capture.FAILED_SCANS_DIR).rename(restored / "offline")
    record = reservations.records(restored)[source.load_id]
    assert record.pairs == 2 and part not in dict(record.pages)
    assert not any(name.startswith("page_0006.tif") for name, _ in record.pages)
    with pytest.raises(CaptureError, match="overlap"):
        evidence.check_saved_pages(restored, {sha})


@pytest.mark.parametrize("field", ["front_input_sha256", "back_input_sha256"])
def test_deleted_ordinary_import_can_still_be_restored_and_must_not_be_recovered_again(
        tmp_path, source, field):
    from card_grading import activity

    cards = tmp_path / catalogue.CATALOGUE_FILE
    old = {"card_id": "Other-0001", "load_id": "b" * 32, field: dict(source.sealed)["page_0002.tif"]}
    capture.write_catalogue(cards, list(old), [old])
    columns, _ = capture.read_catalogue(cards)
    activity.commit(tmp_path, "Remove earlier import", (columns, []), kind="delete")
    assert not capture.read_catalogue(cards)[1]
    with pytest.raises(CaptureError, match="overlap"):
        reservations.reserve(tmp_path, source, _decision(source))
    assert not reservations.records(tmp_path)


@pytest.mark.parametrize("conflict", ["load_id", "front_input_sha256", "back_input_sha256"])
def test_existing_catalogue_wins_before_a_decision_is_installed(tmp_path, source, conflict):
    row = {"card_id": "Old-0001", conflict: source.load_id if conflict == "load_id"
           else dict(source.sealed)["page_0002.jpg"]}
    capture.write_catalogue(tmp_path / catalogue.CATALOGUE_FILE, list(row), [row])
    with pytest.raises(CaptureError, match="overlap"):
        reservations.reserve(tmp_path, source, _decision(source))
    assert reservations.records(tmp_path) == {}
    assert not (tmp_path / recovery_archive.RECOVERIES).exists()


def test_archive_created_before_an_interruption_needs_the_same_decision(tmp_path, source, monkeypatch):
    decision = _decision(source)
    real = catalogue.commit_review
    monkeypatch.setattr(catalogue, "commit_review", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError, match="disk"):
        reservations.reserve(tmp_path, source, decision)
    assert not reservations.records(tmp_path)
    stored = recovery_archive.read_recovery(tmp_path, source.load_id)
    monkeypatch.setattr(catalogue, "commit_review", real)
    wrong = copy.deepcopy(decision)
    wrong["positions"][0]["front_page"] = 2
    with pytest.raises(CaptureError):
        reservations.reserve(tmp_path, source, wrong)
    assert reservations.reserve(tmp_path, source, decision) == stored


def test_verified_backup_keeps_recovery_receipt_without_advancing_it(tmp_path, source, disk):
    package = reservations.reserve(tmp_path, source, _decision(source))
    backup.back_up(tmp_path, disk)
    target = disk / tmp_path.name
    assert reservations.records(target) == reservations.records(tmp_path)
    assert recovery_archive.read_recovery(target, package.load_id) == package
    backup.back_up(tmp_path, disk)
    assert not capture.read_catalogue(target / catalogue.CATALOGUE_FILE)[1]
    with pytest.raises(CaptureError):
        package.verify_current(target)


@pytest.mark.parametrize("fault", ["lost-pin", "lost-package", "changed-pin", "changed-pages",
                                   "published-in-backup", "lost-target-package"])
def test_older_library_cannot_destroy_a_recovery_pin(tmp_path, source, disk, fault):
    package = reservations.reserve(tmp_path, source, _decision(source))
    backup.back_up(tmp_path, disk)
    target = disk / tmp_path.name
    if fault == "lost-pin":
        catalogue.commit_review(tmp_path, lambda db: db.execute("DELETE FROM pilot_recoveries"))
    elif fault in ("lost-package", "lost-target-package"):
        root = target if fault.startswith("lost-target") else tmp_path
        folder = root / recovery_archive.RECOVERIES / package.load_id
        shutil.move(folder, root / "offline")
    elif fault == "changed-pin":
        catalogue.commit_review(tmp_path, lambda db: db.execute("UPDATE pilot_recoveries SET digest=?", ("9"*64,)))
    elif fault == "changed-pages":
        catalogue.commit_review(tmp_path, lambda db: db.execute("UPDATE pilot_recoveries SET pages='[]'"))
    else:
        pin = reservations.records(target)[package.load_id]
        alternate = replace(pin, published=(("Review-0001", "yesterday"), ("Review-0002", "yesterday")))
        catalogue.commit_review(target, lambda db: db.execute("UPDATE pilot_recoveries SET published=?",
                                                              (alternate.encode()[-1],)))
    before = reservations.records(target)
    with pytest.raises(backup.BackupError):
        backup.back_up(tmp_path, disk)
    assert reservations.records(target) == before


def test_historical_read_cannot_migrate_an_older_backup(tmp_path):
    old = tmp_path / catalogue.CATALOGUE_DB_FILE
    with sqlite3.connect(old) as db:
        db.execute("CREATE TABLE cards(name)")
    before = evidence.digest(old)
    assert reservations.records(tmp_path) == {}
    assert before == evidence.digest(old)
    assert [old] == list(tmp_path.iterdir())


@pytest.mark.parametrize("changed", ["reader", "committed", "checkpoint", "replace"])
def test_receipts_recheck_a_cold_snapshot_if_the_library_opens_during_measurement(
        tmp_path, source, monkeypatch, changed):
    """Another lane can open a WAL after the first file check. Never trust the stale read."""
    import contextlib
    import os

    package = reservations.reserve(tmp_path, source, _decision(source))
    file = tmp_path / catalogue.CATALOGUE_DB_FILE
    assert all(not file.with_name(file.name + suffix).exists() for suffix in catalogue.DB_TRANSIENT_SUFFIXES)
    read = reservations._records
    fired = False

    with contextlib.ExitStack() as keep:
        def opening(db):
            nonlocal fired
            result = read(db)
            if not fired:
                fired = True
                if changed == "replace":
                    copy = tmp_path / "swapped"
                    copy.write_bytes(file.read_bytes())
                    os.replace(copy, file)
                else:
                    active = keep.enter_context(contextlib.closing(sqlite3.connect(file)))
                    assert active.execute("SELECT COUNT(*) FROM pilot_recoveries").fetchone()[0] == 1
                    if changed in ("committed", "checkpoint"):
                        active.execute("DELETE FROM pilot_recoveries")
                        active.commit()
                        if changed == "checkpoint":
                            active.close()
            return result

        monkeypatch.setattr(reservations, "_records", opening)
        if changed == "replace":
            with pytest.raises(CaptureError):
                reservations.records(tmp_path)
        elif changed == "reader":
            assert reservations.records(tmp_path)[package.load_id].matches(package)
        else:
            assert reservations.records(tmp_path) == {}
    assert fired
