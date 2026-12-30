"""Deletion recovery must keep owner-write per original path, even when every image shares one digest."""

import hashlib
import io
import json
import os
import stat
from contextlib import closing

import pytest
from PIL import Image

from card_grading import activity, app, capture, catalogue


@pytest.fixture
def retained(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected scanner or background work")

    for name in ("scan_pages", "list_scanners", "find_scanner", "inspect_scanner"):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(app.CardApp, "_go_on", forbidden)
    stream = io.BytesIO()
    Image.new("RGB", (30, 42), "navy").save(stream, "JPEG")
    data = stream.getvalue()
    row = dict(card_id="Box-0001", batch="Box", position="1", status="ok", scan_pairing="direct")
    for i, side in enumerate(("front", "back"), 1):
        row[f"{side}_file"] = f"images/Box/Box-0001_{side}.jpg"
        row[f"{side}_original"] = f"originals/Box/Box-0001_source_{i}.jpg"
        row[f"{side}_input_sha256"] = row[f"{side}_crop_sha256"] = hashlib.sha256(data).hexdigest()
        for field in ("file", "original"):
            path = tmp_path / row[f"{side}_{field}"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o600)
    app.write_catalogue(tmp_path, [], [row])
    saved, = app.read_catalogue(tmp_path)[1]
    # A private test account's restrictive mask must not hide an overly permissive restore.
    previous = os.umask(0o022)
    try:
        yield saved, data
    finally:
        os.umask(previous)


@pytest.mark.parametrize("readonly", ["front", "back"])
@pytest.mark.parametrize("route", ["undo", "rollback", "startup"])
@pytest.mark.parametrize("prefix", ["", "./"])
def test_delete_preserves_each_original_mode(tmp_path, retained, monkeypatch, readonly, route, prefix):
    row, data = retained
    if prefix:
        row[f"{readonly}_original"] = prefix + row[f"{readonly}_original"]
        app.write_catalogue(tmp_path, [], [row])
        row, = app.read_catalogue(tmp_path)[1]
    paths = [tmp_path / row[f"{side}_{key}"] for side in ("front", "back") for key in ("file", "original")]
    locked = tmp_path / row[f"{readonly}_original"]
    assert capture.archived_source(tmp_path, row, readonly) == locked
    locked.chmod(0o400)

    def fail_before_commit(*args, **kwargs):
        assert not any(path.exists() for path in paths)
        if route == "startup":
            # Simulate losing the process before its in-process rollback can run.
            patch.setattr(activity, "recover", lambda _: None)
        raise OSError("event write failed")

    with closing(app.CardApp(tmp_path, "", "")) as api, monkeypatch.context() as patch:
        if route == "undo":
            event = api.delete_card(row["card_id"], activity.version(row))
            assert not any(path.exists() for path in paths)
            assert catalogue.count_cards(tmp_path) == 0
        else:
            patch.setattr(activity, "_event", fail_before_commit)
            with pytest.raises(OSError, match="event write failed"):
                api.delete_card(row["card_id"], activity.version(row))
            assert catalogue.count_cards(tmp_path) == 1
            assert not catalogue.review_data(tmp_path, "SELECT id FROM activity WHERE kind='delete'")
            assert bool(catalogue.review_data(tmp_path, "SELECT files FROM image_recovery")) == (route == "startup")
            assert all(path.exists() == (route == "rollback") for path in paths)

    with closing(app.CardApp(tmp_path, "", "")) as reopened:
        if route == "undo":
            assert activity.undo(reopened, {"id": event["activity_id"]})["restored"]
        assert not catalogue.review_data(tmp_path, "SELECT files FROM image_recovery")
        restored, = app.read_catalogue(tmp_path)[1]
        assert activity.version(restored) == activity.version(row)
        assert all(path.read_bytes() == data for path in paths)
        assert {p.name: oct(stat.S_IMODE(p.stat().st_mode)) for p in paths} == {
            p.name: "0o400" if p == locked else "0o600" for p in paths
        }


@pytest.mark.parametrize("saved,current", [(0o600, 0o400), (0o400, 0o600)])
def test_undo_reuses_an_identical_retained_file_without_chmod(tmp_path, retained, saved, current):
    row, data = retained
    source = tmp_path / row["front_original"]
    source.chmod(saved)
    with closing(app.CardApp(tmp_path, "", "")) as api:
        event = api.delete_card(row["card_id"], activity.version(row))
        assert not source.exists()
        # An incremental backup may already have a byte-identical original with its own mode.
        source.write_bytes(data)
        source.chmod(current)
        before = source.stat()
        activity.undo(api, {"id": event["activity_id"]})
        after = source.stat()
        assert source.read_bytes() == data
        assert (after.st_ino, after.st_ctime_ns) == (before.st_ino, before.st_ctime_ns)
        assert stat.S_IMODE(after.st_mode) == current


def test_legacy_recovery_map_restores_private_bytes(tmp_path, retained):
    row, data = retained
    digest = hashlib.sha256(data).hexdigest()
    files = {row[key]: digest for key in ("front_original", "front_file")}

    def interrupt(db):
        db.execute("INSERT INTO activity_images (digest,body) VALUES (?,?)", (digest, data))
        db.execute("INSERT INTO image_recovery (slot,files) VALUES (1,?)", (json.dumps(files),))

    catalogue.commit_review(tmp_path, interrupt)
    for name in files:
        (tmp_path / name).unlink()
    with closing(app.CardApp(tmp_path, "", "")):
        assert not catalogue.review_data(tmp_path, "SELECT files FROM image_recovery")
        for name in files:
            path = tmp_path / name
            assert path.read_bytes() == data
            assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("damaged", ["[", "null", "false", "[1]", '["originals/missing.jpg"]',
                                     '["images/Box/Box-0001_front.jpg"]'])
def test_unreadable_modes_keep_journal_intact_until_repaired(tmp_path, retained, damaged):
    row, data = retained
    original = row["front_original"]
    files = {row[name]: hashlib.sha256(data).hexdigest() for name in ("front_file", "front_original")}

    def interrupt(db):
        db.execute("INSERT INTO activity_images (digest,body) VALUES (?,?)", (files[original], data))
        db.execute("INSERT INTO image_recovery (slot,files) VALUES (1,?)", (json.dumps(files),))
        db.execute("INSERT INTO meta VALUES ('image_recovery_readonly',?)", (damaged,))

    catalogue.commit_review(tmp_path, interrupt)
    for name in files:
        (tmp_path / name).unlink()
    with pytest.raises(activity.ApiError, match="original file record") as caught:
        activity.recover(tmp_path)
    assert caught.value.status == 409
    assert all(not (tmp_path / name).exists() for name in files)
    modes = "SELECT value FROM meta WHERE key='image_recovery_readonly'"
    assert catalogue.review_data(tmp_path, modes) == [(damaged,)]
    assert catalogue.review_data(tmp_path, "SELECT files FROM image_recovery") == [(json.dumps(files),)]

    catalogue.commit_review(tmp_path, lambda db: db.execute(
        "UPDATE meta SET value=? WHERE key='image_recovery_readonly'", (json.dumps([original]),)))
    activity.recover(tmp_path)
    assert not catalogue.review_data(tmp_path, modes)
    assert not catalogue.review_data(tmp_path, "SELECT files FROM image_recovery")
    for name in files:
        assert (tmp_path / name).read_bytes() == data
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == (0o400 if name == original else 0o600)


def test_legacy_delete_clears_only_the_companion_record(tmp_path, retained):
    def old_client(db):
        db.execute("INSERT INTO meta VALUES ('unrelated', 'keep')")
        db.execute("INSERT INTO image_recovery (slot,files) VALUES (1,'{}')")
        db.execute("INSERT INTO meta VALUES ('image_recovery_readonly', '[]')")
        db.execute("DELETE FROM image_recovery")
        db.execute("INSERT INTO image_recovery (slot,files) VALUES (1,'{}')")

    catalogue.commit_review(tmp_path, old_client)
    assert catalogue.review_data(tmp_path, "SELECT value FROM meta WHERE key='unrelated'") == [("keep",)]
    assert not catalogue.review_data(tmp_path, "SELECT value FROM meta WHERE key='image_recovery_readonly'")
    activity.recover(tmp_path)
