"""A process can stop between any two backup renames, without running finally blocks."""

import contextlib
import errno
import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from card_grading import backup, backup_publication, capture, catalogue, prices
from test_backup_space import IMAGE, ORIGINAL, PART, _reopen, _save


def _offline(patch):
    def forbidden(*args, **kwargs):
        pytest.fail("Backup and reopen must not dispatch a scan or connect to a service")

    for name in ("scan_into_library", "scan_pages", "find_scanner", "list_scanners", "inspect_scanner"):
        patch.setattr(capture, name, forbidden)
    patch.setattr(socket.socket, "connect", forbidden)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    _offline(monkeypatch)


def _crash(work, phase):
    # Only this disposable, isolated child may exit between operations.
    assert Path.home() == work / "private-home"
    assert (work / "test-child").read_text() == phase
    target = work / "disk" / "library"
    replace, link = os.replace, os.link

    def no_links(src, dst):
        if Path(src).is_relative_to(target):
            raise OSError(errno.ENOTSUP, "no links")
        return link(src, dst)

    def stop(src, dest):
        if dest == target / "cards.db" and phase == "before-db":
            os._exit(83)
        replace(src, dest)
        if (dest == target / IMAGE and phase in ("after-image", "no-links", "rollback")
                or dest == target / backup_publication.MARKER and phase == "marked"
                or dest == target / "cards.db" and phase == "after-db"
                or Path(dest).name == Path(PART).parent.name and phase == "retired"):
            os._exit(83)

    with pytest.MonkeyPatch.context() as patch:
        _offline(patch)
        patch.setattr(os, "replace", stop)
        if phase == "no-links":
            patch.setattr(os, "link", no_links)
        if phase == "rollback":
            catalogue.read_catalogue(target / "cards.csv")
        else:
            backup.back_up(work / "library", work / "disk")


def _stop_child(work, phase):
    home = work / "private-home"
    home.mkdir(exist_ok=True)
    (work / "test-child").write_text(phase)
    path = Path(__file__).resolve()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home),
               PYTHONPATH=os.pathsep.join((str(path.parents[1] / "src"), os.environ.get("PYTHONPATH", ""))))
    child = subprocess.run([sys.executable, "-B", str(path), str(work), phase], env=env, timeout=30)
    assert child.returncode == 83


def _prepare(work):
    library, disk = work / "library", work / "disk"
    disk.mkdir()
    before = _save(library, b"before")
    for name, content in ((ORIGINAL, b"untouched"), (PART, b"before")):
        (library / name).parent.mkdir(parents=True, exist_ok=True)
        (library / name).write_bytes(content)
    capture._save_failed_meta(library, (library / PART).parent.name, {"batch": "Box"})
    (library / prices.PENDING_FILE).write_bytes(b"pending")
    with contextlib.closing(sqlite3.connect(library / "prices.db")) as db, db:
        db.execute("CREATE TABLE guide AS SELECT 1 AS version")
    backup.back_up(library, disk)
    target = disk / library.name
    (target / "notes.txt").write_bytes(b"unrelated")
    (library / prices.PENDING_FILE).unlink()
    with contextlib.closing(sqlite3.connect(library / "prices.db")) as db, db:
        db.execute("UPDATE guide SET version=2")
    after = _save(library, b"after")
    (library / PART).write_bytes(b"after")
    return library, disk, target, before, after


@pytest.mark.parametrize("phase", ["marked", "after-image", "before-db", "after-db", "retired", "no-links"])
def test_reopen_after_exit(tmp_path, phase):
    library, disk, target, before, after = _prepare(tmp_path)
    history, = (target / "catalogues").glob("cards-*.csv")
    old_history = history.read_bytes()
    old_db = (target / "cards.db").read_bytes()
    original = (target / ORIGINAL).stat()
    _stop_child(tmp_path, phase)
    if phase == "after-db":
        _reopen(target, after, b"after")
    else:
        _reopen(target, before, b"before")
        assert (target / "cards.db").read_bytes() == old_db
        assert list((target / "catalogues").glob("cards-*.csv")) == [history]
    assert (target / prices.PENDING_FILE).exists() == (phase != "after-db")
    with contextlib.closing(sqlite3.connect(target / "prices.db")) as db:
        assert db.execute("SELECT version FROM guide").fetchone() == (2 if phase == "after-db" else 1,)
    backup.back_up(library, disk)
    _reopen(target, after, b"after")
    pending, = (target / "catalogues").glob("recovery-*/" + prices.PENDING_FILE)
    assert pending.read_bytes() == b"pending"
    _reopen(library, after, b"after")
    assert history.read_bytes() == old_history
    assert (target / "notes.txt").read_bytes() == b"unrelated"
    assert (target / ORIGINAL).stat().st_ino == original.st_ino
    previous, = (target / "catalogues").glob("recovery-*/" + PART)
    assert previous.read_bytes() == b"before"


@pytest.mark.parametrize("thread_only", [True, False])
def test_reentrant_lock_never_rolls_back_active_publication(tmp_path, monkeypatch, thread_only):
    library, disk, target, _, after = _prepare(tmp_path)
    verify = backup._verify_media
    checked = []

    def locked(folder, *args, **options):
        if folder == target:
            with capture.catalogue_lock(target):
                assert catalogue.catalogue_exists(target) and backup_publication.pending(target)
                checked.append(True)
        return verify(folder, *args, **options)

    if thread_only:
        monkeypatch.setattr(capture, "fcntl", None)
    with monkeypatch.context() as patch:
        patch.setattr(backup, "_verify_media", locked)
        backup.back_up(library, disk)
    assert checked == [True]
    _reopen(target, after, b"after")


def test_rollback_can_itself_be_interrupted(tmp_path):
    library, _, target, before, after = _prepare(tmp_path)
    _stop_child(tmp_path, "before-db")
    _stop_child(tmp_path, "rollback")
    assert backup_publication.pending(target)
    assert catalogue.review_data(target, "SELECT 1") == [(1,)]
    _reopen(target, before, b"before")
    _reopen(library, after, b"after")


def test_retry_uses_latest_source_but_keeps_last_completed_history(tmp_path):
    library, disk, target, before, _ = _prepare(tmp_path)
    _stop_child(tmp_path, "before-db")
    latest = _save(library, b"latest")
    (library / PART).write_bytes(b"latest")
    backup.back_up(library, disk)
    _reopen(target, latest, b"latest")
    history = sorted((target / "catalogues").glob("cards-*.csv"))
    assert [catalogue._read_csv_raw(path)[1] for path in history] == [[before], [latest]]
    previous, = (target / "catalogues").glob("recovery-*/" + PART)
    assert previous.read_bytes() == b"before"


def test_first_backup_has_no_db_yet_when_app_opens(tmp_path):
    from card_grading.app import CardApp

    library, disk = tmp_path / "library", tmp_path / "disk"
    target = disk / library.name
    target.mkdir(parents=True)
    (target / "notes.txt").write_bytes(b"unrelated")
    row = _save(library, b"new")
    _stop_child(tmp_path, "before-db")
    assert (target / "cards.csv").is_file() and not (target / "cards.db").exists()
    CardApp(target, url="", grader_url="")
    assert not (target / IMAGE).exists() and not catalogue.catalogue_exists(target)
    assert not list((target / "catalogues").glob("cards-*.csv"))
    assert (target / "notes.txt").read_bytes() == b"unrelated"
    backup.back_up(library, disk)
    assert capture.read_catalogue(target / "cards.csv")[1] == [row]
    backup._verify_media(target, [row], {})


@pytest.mark.parametrize("fault", [
    "image", "history", "symlink", "receipt", "undo", "database", "committed", "extra", "manifest",
])
def test_conflict_keeps_both_copies_without_partial_undo(tmp_path, fault):
    library, disk, target, _, after = _prepare(tmp_path)
    _stop_child(tmp_path, "after-db" if fault == "committed" else "before-db")
    stage, = target.glob(".transfer-stage-*")
    marker = target / backup_publication.MARKER
    if fault == "symlink":
        (target / "images").rename(tmp_path / "outside")
        (target / "images").symlink_to(tmp_path / "outside", target_is_directory=True)
    elif fault == "extra":
        (stage / "unrelated.txt").write_bytes(b"keep me")
    elif fault == "manifest":
        (stage / "publication.json").write_bytes(b"{}")
    elif fault == "history":
        old_part, = (target / "catalogues").glob("recovery-*/" + PART)
        old_part.write_bytes(b"unrelated")
    elif fault == "receipt":
        marker.write_bytes(b"{")
    elif fault == "undo":
        for path in (stage / ".previous").iterdir():
            if path.read_bytes() == b"beforefront":
                path.unlink()
                break
        else:
            pytest.fail("no previous front")
    elif fault == "database":
        (stage / "cards.db").unlink()
    else:
        (target / IMAGE).write_bytes(b"edited")

    def snapshot():
        return {p: p.read_bytes() for p in target.rglob("*") if p.is_file()}

    before = snapshot()
    for attempt in (lambda: capture.read_catalogue(target / "cards.csv"), lambda: backup.back_up(library, disk)):
        with pytest.raises(OSError, match="interrupted backup"):
            attempt()
        assert snapshot() == before and marker.exists()
    if fault == "symlink":
        assert (tmp_path / "outside" / Path(IMAGE).name).read_bytes() == b"afterfront"
    _reopen(library, after, b"after")


if __name__ == "__main__":
    _crash(Path(sys.argv[1]), sys.argv[2])
