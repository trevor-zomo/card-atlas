"""Tests for the SQLite-backed library catalogue with transparent CSV compatibility."""

from __future__ import annotations

import csv
import os
import sqlite3
from pathlib import Path

from card_grading import backup, capture, catalogue


def _sample_rows() -> tuple[list[str], list[dict[str, str]]]:
    cols = ["card_id", "batch", "player", "year", "brand", "card_number", "triage", "ai_grade"]
    rows = [
        {"card_id": "box01-0001", "batch": "box01", "player": "Nolan Ryan", "year": "1981",
         "brand": "Fleer", "card_number": "57", "triage": "", "ai_grade": "8"},
        {"card_id": "box01-0002", "batch": "box01", "player": "Reggie Jackson", "year": "1981",
         "brand": "Fleer", "card_number": "650", "triage": "submit", "ai_grade": "9"},
    ]
    return cols, rows


def test_write_and_read_use_sqlite_and_mirror_csv(tmp_path: Path) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)

    db_path = tmp_path / "cards.db"
    assert csv_path.is_file()
    assert db_path.is_file()

    got_cols, got_rows = capture.read_catalogue(csv_path)
    assert got_cols == cols
    assert got_rows == rows
    assert catalogue.count_cards(tmp_path) == 2
    assert catalogue.get_card(tmp_path, "box01-0002")["player"] == "Reggie Jackson"
    assert catalogue.get_card(tmp_path, "missing") is None


def test_external_csv_edit_is_detected_and_reimported(tmp_path: Path) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)

    # Simulate an external tool / spreadsheet editing cards.csv directly
    rows[0]["player"] = "Nolan Ryan (Edited)"
    with open(csv_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()
        writer.writerows(rows)
    st = csv_path.stat()
    os.utime(csv_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))

    _, reloaded = capture.read_catalogue(csv_path)
    assert reloaded[0]["player"] == "Nolan Ryan (Edited)"
    assert catalogue.get_card(tmp_path, "box01-0001")["player"] == "Nolan Ryan (Edited)"


def test_upsert_and_delete_single_card(tmp_path: Path) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)

    updated = dict(rows[0], player="Tom Seaver", extra_note="clean")
    catalogue.upsert_card(tmp_path, updated, lock_fn=capture.catalogue_lock)
    assert catalogue.count_cards(tmp_path) == 2
    got = catalogue.get_card(tmp_path, "box01-0001")
    assert got["player"] == "Tom Seaver" and got["extra_note"] == "clean"

    new_row = {"card_id": "box01-0003", "batch": "box01", "player": "Rickey Henderson"}
    catalogue.upsert_card(tmp_path, new_row, lock_fn=capture.catalogue_lock)
    assert catalogue.count_cards(tmp_path) == 3

    assert catalogue.delete_card(tmp_path, "box01-0002", lock_fn=capture.catalogue_lock) is True
    assert catalogue.delete_card(tmp_path, "box01-0002", lock_fn=capture.catalogue_lock) is False
    assert catalogue.count_cards(tmp_path) == 2


def test_sqlite_only_mode_and_backup_exports_csv(tmp_path: Path, monkeypatch) -> None:
    lib = tmp_path / "lib"
    dest = tmp_path / "backup"
    lib.mkdir()
    dest.mkdir()

    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    cols, rows = _sample_rows()
    capture.write_catalogue(lib / "cards.csv", cols, rows)

    assert (lib / "cards.db").is_file()
    assert not (lib / "cards.csv").exists()
    assert capture.read_catalogue(lib / "cards.csv") == (cols, rows)

    copied, total = backup.back_up(lib, dest)
    assert copied == 1 and total == 1
    assert (dest / "lib" / "cards.db").is_file()
    assert (dest / "lib" / "cards.csv").is_file()
    with sqlite3.connect(str(dest / "lib" / "cards.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 2


def _corrupt(path: Path) -> None:
    for extra in ("-wal", "-shm"):
        Path(str(path) + extra).unlink(missing_ok=True)
    path.write_bytes(b"this is not a database " * 200)


def test_without_csv_sync_a_change_is_kept_beside_an_older_csv(tmp_path: Path, monkeypatch) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)   # (the library has a cards.csv from before)

    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    rows[0]["ai_grade"] = "10"
    capture.write_catalogue(csv_path, cols, rows)
    # the old cards.csv lies there still: it is not taken for an edit from outside
    assert "Nolan Ryan,1981,Fleer,57,,8" in csv_path.read_text()
    assert capture.read_catalogue(csv_path)[1][0]["ai_grade"] == "10"
    assert catalogue.get_card(tmp_path, "box01-0001")["ai_grade"] == "10"

    # ... nor is the cards.csv that a backup writes into the library
    backup_to = tmp_path / "backup"
    backup_to.mkdir()
    library = tmp_path / "lib"
    capture.write_catalogue(library / "cards.csv", cols, rows)
    backup.back_up(library, backup_to)
    assert (library / "cards.csv").is_file()
    rows[1]["triage"] = "pass"
    capture.write_catalogue(library / "cards.csv", cols, rows)
    assert capture.read_catalogue(library / "cards.csv")[1][1]["triage"] == "pass"

    # a cards.csv that is changed afterwards is an edit from outside, as ever
    rows[0]["player"] = "Edited By Hand"
    with open(csv_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()
        writer.writerows(rows)
    assert capture.read_catalogue(csv_path)[1][0]["player"] == "Edited By Hand"


def test_a_library_of_the_database_alone_has_a_catalogue(tmp_path: Path, monkeypatch) -> None:
    assert not capture.catalogue_exists(tmp_path)
    cols, rows = _sample_rows()
    capture.write_catalogue(tmp_path / "cards.csv", cols, rows)
    # cards.csv removed, cards.db left: the cards are still there (see the notes of catalogue.py)
    (tmp_path / "cards.csv").unlink()
    assert capture.catalogue_exists(tmp_path)
    assert capture.read_catalogue(tmp_path / "cards.csv") == (cols, rows)
    assert catalogue.count_cards(tmp_path) == 2

    # the programs that work on a catalogue take it for one: none says that there is nothing to work on
    from card_grading import identify, pricedb, prices
    read, _ = identify.identify_library(tmp_path, url="http://127.0.0.1:9", batch="no-such-box")
    assert read == []
    monkeypatch.setattr(prices, "load_guide", lambda library: (_ for _ in ()).throw(prices.PriceError("no guide")))
    try:
        prices.price_library(tmp_path)
    except prices.PriceError as error:
        assert "no catalogue" not in str(error)
    def reached(*args, **kwargs):
        raise RuntimeError("reached")

    monkeypatch.setattr(pricedb, "ensure_synced", reached)
    try:
        pricedb.sync_from_api(tmp_path, token="x")
    except RuntimeError as error:
        assert str(error) == "reached"


def test_a_damaged_database_is_set_aside_and_made_anew(tmp_path: Path) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    _corrupt(tmp_path / "cards.db")

    # reading goes on from cards.csv, and the save that follows is not lost and does not fail
    assert capture.read_catalogue(csv_path) == (cols, rows)
    rows[0]["triage"] = "evaluate"
    capture.write_catalogue(csv_path, cols, rows)
    assert capture.read_catalogue(csv_path)[1][0]["triage"] == "evaluate"
    assert len(list(tmp_path.glob("cards.db.damaged-*"))) == 1
    with sqlite3.connect(str(tmp_path / "cards.db")) as conn:
        assert conn.execute("SELECT triage FROM cards WHERE card_id='box01-0001'").fetchone()[0] == "evaluate"


def test_a_database_that_cannot_be_written(tmp_path: Path, monkeypatch) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    # beside a cards.csv the save holds: the file has it, and is what is read while the database is behind
    with monkeypatch.context() as patch:
        patch.setattr(catalogue, "_replace_db_contents", locked)
        rows[1]["ai_grade"] = "7"
        capture.write_catalogue(csv_path, cols, rows)
        assert capture.read_catalogue(csv_path)[1][1]["ai_grade"] == "7"
    assert capture.read_catalogue(csv_path)[1][1]["ai_grade"] == "7"
    assert catalogue.get_card(tmp_path, "box01-0002")["ai_grade"] == "7"   # (and the database has caught up)

    # where the database is the only copy, the save says that it failed
    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    monkeypatch.setattr(catalogue, "_replace_db_contents", locked)
    try:
        capture.write_catalogue(csv_path, cols, rows)
    except catalogue.CatalogueError as error:
        assert "could not be written" in str(error) and isinstance(error, OSError)
    else:
        raise AssertionError("the failed save went unnoticed")


def test_an_only_copy_that_cannot_be_read_is_not_an_empty_library(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    assert not csv_path.exists()
    _corrupt(tmp_path / "cards.db")
    for read in (lambda: capture.read_catalogue(csv_path), lambda: catalogue.count_cards(tmp_path)):
        try:
            read()
        except catalogue.CatalogueError as error:
            assert "could not be read" in str(error)
        else:
            raise AssertionError("a database that cannot be read passed for an empty library")


def test_upsert_keeps_what_it_is_not_given_and_every_row_gets_a_new_column(tmp_path: Path) -> None:
    cols, rows = _sample_rows()
    capture.write_catalogue(tmp_path / "cards.csv", cols, rows)
    catalogue.upsert_card(tmp_path, {"card_id": "box01-0001", "extra": "x"}, lock_fn=capture.catalogue_lock)

    got_cols, got_rows = capture.read_catalogue(tmp_path / "cards.csv")
    assert got_cols == [*cols, "extra"]
    assert got_rows[0] == {**rows[0], "extra": "x"}     # (the player and the box are kept)
    assert got_rows[1] == {**rows[1], "extra": ""}
    with open(tmp_path / "cards.csv", newline="") as f:
        assert list(csv.DictReader(f)) == got_rows


def test_busy_database_cannot_reimport_old_mirror(tmp_path, monkeypatch):
    path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(path, cols, rows)
    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    rows[0]["ai_grade"] = "9"
    capture.write_catalogue(path, cols, rows)
    real = catalogue._connect
    attempts = 0

    def locked_once(db):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(db)

    monkeypatch.setattr(catalogue, "_connect", locked_once)
    assert capture.read_catalogue(path)[1] == rows
    assert catalogue.get_card(tmp_path, rows[0]["card_id"])["ai_grade"] == "9"
    assert capture.read_catalogue(path)[1] == rows


def test_rapid_backups_restore_latest_even_with_old_csv(tmp_path, monkeypatch):
    for mode in ("0", "1"):
        lib = tmp_path / f"library-{mode}"
        dest = tmp_path / f"backup-{mode}"
        dest.mkdir()
        cols, rows = _sample_rows()
        catalogue.write_catalogue(lib / "cards.csv", cols, rows, sync_csv=True)
        backup.back_up(lib, dest)
        monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", mode)
        rows[0]["ai_grade"] = "9"
        capture.write_catalogue(lib / "cards.csv", cols, rows)
        backup.back_up(lib, dest)
        saved = dest / lib.name
        assert capture.read_catalogue(saved / "cards.csv")[1] == rows
        archives = list((saved / "catalogues").glob("cards-*.csv"))
        assert len(archives) == 2
        assert sorted(catalogue._read_csv_raw(a)[1][0]["ai_grade"] for a in archives) == ["8", "9"]
