"""A failed incremental backup must leave one usable generation of crops, queue and catalogue."""

import errno
import hashlib
import os
import shutil
from pathlib import Path

import pytest

from card_grading import backup, capture, catalogue

IMAGE = "images/box-0001_front.jpg"
OTHER = "images/box-0001_back.jpg"
ORIGINAL = "originals/box-0001.tif"
PART = "failed_scans/Box-20261228-120000-000001/page_0001.part"


def _save(library, data):
    row = {"card_id": "box-0001", "scanned_at": "today"}
    for side, relative in (("front", IMAGE), ("back", OTHER)):
        path = library / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data + side.encode())
        row[side + "_file"] = relative
        row[side + "_crop_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    catalogue.write_catalogue(library / "cards.csv", [], [row], sync_csv=True)
    return row


def _reopen(library, row, data):
    assert catalogue.read_catalogue(library / "cards.csv")[1] == [row]
    assert catalogue._read_csv_raw(library / "cards.csv")[1] == [row]
    backup._verify_media(library, [row], {})
    assert (library / IMAGE).read_bytes() == data + b"front"
    assert (library / OTHER).read_bytes() == data + b"back"
    assert (library / ORIGINAL).read_bytes() == b"untouched"
    assert (library / PART).read_bytes() == data
    assert not list(library.glob(".transfer-*"))


@pytest.mark.parametrize("fault", [
    "image-copy", "database-copy", "image-published", "before-database", "after-database", "no-links", "cancel",
])
def test_interrupted_backup_reopens_and_retries(tmp_path, monkeypatch, fault):
    library, disk = tmp_path / "library", tmp_path / "disk"
    target = disk / library.name
    disk.mkdir()
    before = _save(library, b"before")
    for path, content in ((library / ORIGINAL, b"untouched"), (library / PART, b"before")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    capture._save_failed_meta(library, (library / PART).parent.name, {"batch": "Box"})
    backup.back_up(library, disk)
    unrelated = target / "my-notes.txt"
    unrelated.write_bytes(b"unrelated")
    history, = (target / "catalogues").glob("cards-*.csv")
    original_history = history.read_bytes()
    old_db = (target / "cards.db").read_bytes()
    after = _save(library, b"after")
    (library / PART).write_bytes(b"after")
    original = (target / ORIGINAL).stat()
    replace, copy, link = os.replace, shutil.copy2, os.link

    def full(*args):
        raise OSError(errno.ENOSPC, "disk full")

    def copy_interrupted(src, dst, *args, **kwargs):
        assert Path(src) != library / ORIGINAL
        if fault == "image-copy" and src == library / IMAGE:
            Path(dst).write_bytes(b"short")
            full()
        return copy(src, dst, *args, **kwargs)

    def rename_interrupted(src, dst):
        if Path(dst) == target / "cards.db" and fault == "cancel":
            raise KeyboardInterrupt("cancelled")
        if Path(dst) == target / "cards.db" and fault in ("before-database", "no-links"):
            full()
        replace(src, dst)
        if Path(dst) == target / "cards.db" and fault == "after-database":
            raise InterruptedError("after rename")
        if Path(dst) == target / IMAGE and fault == "image-published" and Path(dst).read_bytes() == b"afterfront":
            raise InterruptedError("after rename")

    def no_links(src, dst, *args, **kwargs):
        if Path(src).is_relative_to(target):
            raise OSError(errno.ENOTSUP, "unsupported")
        return link(src, dst, *args, **kwargs)

    expected = KeyboardInterrupt if fault == "cancel" else OSError
    with monkeypatch.context() as patch, pytest.raises(expected, match="disk full|after rename|cancelled"):
        patch.setattr(shutil, "copy2", copy_interrupted)
        patch.setattr(os, "replace", rename_interrupted)
        if fault == "database-copy":
            patch.setattr(catalogue, "backup_database", full)
        if fault == "no-links":
            patch.setattr(os, "link", no_links)
        backup.back_up(library, disk)

    _reopen(library, after, b"after")
    if fault == "after-database":
        _reopen(target, after, b"after")
    else:
        assert (target / "cards.db").read_bytes() == old_db
        _reopen(target, before, b"before")
        assert list((target / "catalogues").glob("cards-*.csv")) == [history]
    backup.back_up(library, disk)
    _reopen(target, after, b"after")
    assert original.st_ino == (target / ORIGINAL).stat().st_ino
    assert unrelated.read_bytes() == b"unrelated"
    assert history.read_bytes() == original_history
    old_part, = (target / "catalogues").glob("recovery-*/" + PART)
    assert old_part.read_bytes() == b"before"
