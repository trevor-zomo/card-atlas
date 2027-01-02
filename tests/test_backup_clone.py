"""A same-name unversioned copy is not proof that its current edits can be replaced."""

import hashlib
import shutil
import threading
from types import SimpleNamespace

import pytest

from card_grading import activity, backup, catalogue


def _copies(tmp_path):
    library, disk = tmp_path / "library", tmp_path / "disk"
    target = disk / library.name
    row = {"card_id": "Box-0001", "scanned_at": "today", "note": "first",
           "front_file": "images/front.jpg", "front_crop_sha256": hashlib.sha256(b"first").hexdigest()}
    catalogue.write_catalogue(library / "cards.csv", [], [row], sync_csv=True)
    (library / "images").mkdir()
    (library / row["front_file"]).write_bytes(b"first")
    shutil.copytree(library, target)
    return library, disk, target, row


@pytest.mark.parametrize("changed", ["note", "undo", "image"])
def test_different_work_in_an_unversioned_copy_cannot_disappear(tmp_path, changed):
    library, disk, target, row = _copies(tmp_path)
    if changed == "image":
        (target / row["front_file"]).write_bytes(b"saved separately")
    else:
        columns = activity.read_catalogue(target)[0]
        change = activity.commit(target, "Independent note", (columns, [row | {"note": "in the copy"}]))
        if changed == "undo":
            api = SimpleNamespace(lock=threading.RLock(), library=target, _require_idle_writer=lambda: None)
            activity.undo(api, {"id": change})
    files = {name: (target / name).read_bytes() for name in ("cards.csv", "cards.db", row["front_file"])}
    with pytest.raises(backup.BackupError):
        backup.back_up(library, disk)
    assert files == {name: (target / name).read_bytes() for name in files}
    assert catalogue.get_card(library, row["card_id"]) == row


def test_unedited_clone_can_receive_new_cards_and_then_incremental_updates(tmp_path):
    library, disk, target, row = _copies(tmp_path)
    added = {"card_id": "Box-0002", "scanned_at": "later"}
    for note in ("first", "updated"):
        catalogue.write_catalogue(library / "cards.csv", [], [row | {"note": note}, added])
        backup.back_up(library, disk)
        assert catalogue.get_card(target, row["card_id"])["note"] == note
        assert catalogue.count_cards(target) == 2
    assert len(list((target / "catalogues").glob("cards-*.csv"))) == 2
