"""Tests for the SQLite-backed library catalogue with transparent CSV compatibility."""

from __future__ import annotations

import contextlib
import csv
import errno
import io
import os
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from card_grading import activity, app, backup, capture, card_store, catalogue


def _sample_rows() -> tuple[list[str], list[dict[str, str]]]:
    cols = ["card_id", "batch", "player", "year", "brand", "card_number", "triage", "ai_grade"]
    rows = [
        {"card_id": "box01-0001", "batch": "box01", "player": "Nolan Ryan", "year": "1981",
         "brand": "Fleer", "card_number": "57", "triage": "", "ai_grade": "8"},
        {"card_id": "box01-0002", "batch": "box01", "player": "Reggie Jackson", "year": "1981",
         "brand": "Fleer", "card_number": "650", "triage": "submit", "ai_grade": "9"},
    ]
    return cols, rows


@pytest.mark.usefixtures("csv_mirror")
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
    got_rows[0]["player"] = "not saved"
    assert catalogue.get_card(tmp_path, "box01-0001") == rows[0]
    nested = '{"fields":["first"]}'
    card_store.parse(nested)["fields"].clear()
    assert card_store.parse(nested) == {"fields": ["first"]}


def test_review_reads_see_commits_and_reopen_after_a_database_replacement(tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    cols, rows = _sample_rows()
    for library in (tmp_path, other):
        capture.write_catalogue(library / "cards.csv", cols, rows)
    initial = catalogue.revision(tmp_path)
    replacement = catalogue.revision(other)
    assert initial and replacement and replacement != initial
    connections = []
    connect = catalogue._connect

    def opened(path):
        conn = connect(path)
        connections.append(conn)
        return conn

    monkeypatch.setattr(catalogue, "_connect", opened)
    db = tmp_path / "cards.db"
    with catalogue.review_reads(tmp_path):
        assert catalogue.revision(tmp_path) == initial
        assert catalogue.revision(tmp_path) == initial
        assert len(connections) == 1
        # No transaction may hide a commit from another connection.
        with contextlib.closing(connect(db)) as writer:
            writer.execute("UPDATE meta SET value='next' WHERE key='revision'")
        assert catalogue.revision(tmp_path) == "next"
        assert catalogue.revision(other) == replacement
        os.replace(other / "cards.db", db)
        assert catalogue.revision(tmp_path) == replacement
        with pytest.raises(sqlite3.OperationalError):
            catalogue.review_data(tmp_path, "SELECT * FROM missing_table")
        assert catalogue.revision(tmp_path) == replacement
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


def test_fast_mirror_preserves_column_order_missing_fields_and_csv_quoting(tmp_path):
    cols, rows = _sample_rows()
    rows[0]["player"] = 'María, "Mimi"\r\nGómez'
    rows.append(dict(reversed(list(rows[0].items()))))
    rows.append({"year": "1981", "player": None, "other": "omitted", "card_number": 0})
    expected = io.StringIO(newline="")
    writer = csv.DictWriter(expected, fieldnames=cols, restval="", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    path = tmp_path / "cards.csv"
    catalogue._write_csv_atomic(path, cols, rows)
    assert path.read_bytes() == expected.getvalue().encode()


def test_catalogue_overwrite_only_writes_changed_slots_and_preserves_order(tmp_path):
    path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(path, cols, rows)
    with contextlib.closing(sqlite3.connect(tmp_path / "cards.db")) as db:
        db.executescript("""
            CREATE TABLE changes (op TEXT, slot INTEGER);
            CREATE TRIGGER track_edit AFTER UPDATE ON cards BEGIN INSERT INTO changes VALUES ('edit', new.seq); END;
            CREATE TRIGGER track_add AFTER INSERT ON cards BEGIN INSERT INTO changes VALUES ('add', new.seq); END;
            CREATE TRIGGER track_drop AFTER DELETE ON cards BEGIN INSERT INTO changes VALUES ('drop', old.seq); END;
        """)
        rows[1]["player"] = "Corrected"
        capture.write_catalogue(path, cols, rows)
        assert db.execute("SELECT * FROM changes").fetchall() == [("edit", 1)]
        capture.write_catalogue(path, cols, rows[::-1] + rows[:1])
        assert capture.read_catalogue(path) == (cols, rows[::-1] + rows[:1])
        capture.write_catalogue(path, cols, rows[:1])
        assert capture.read_catalogue(path) == (cols, rows[:1])
        capture.write_catalogue(path, cols, [])
        assert capture.read_catalogue(path) == (cols, [])


def test_review_writes_only_changed_cards_and_rolls_back_everything_on_failure(tmp_path):
    path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    rows.extend(dict(rows[0], card_id=f"extra-{i}") for i in range(40))
    catalogue.write_catalogue(path, cols, rows, sync_csv=False)
    with contextlib.closing(sqlite3.connect(tmp_path / "cards.db")) as db:
        db.execute("CREATE TABLE touched (op TEXT, card TEXT)")
        for op, side in (("INSERT", "new"), ("UPDATE", "new"), ("DELETE", "old")):
            db.execute(f"CREATE TRIGGER log_{op} AFTER {op} ON cards BEGIN "
                       f"INSERT INTO touched VALUES ('{op}', {side}.card_id); END")

        def review(conn):
            conn.execute("INSERT INTO identity_reviews VALUES ('test', '{}')")

        rows[1]["player"] = "Corrected name"
        before = catalogue.revision(tmp_path)
        with pytest.raises(RuntimeError, match="late edit"):
            def check():
                raise RuntimeError("late edit")

            catalogue.commit_review(tmp_path, review, (cols, rows), before_commit=check)
        assert catalogue.revision(tmp_path) == before
        assert not db.execute("SELECT * FROM identity_reviews").fetchall()
        assert not db.execute("SELECT * FROM touched").fetchall()
        assert not db.execute("SELECT 1 FROM card_identifications WHERE player='Corrected name'").fetchall()
        assert catalogue.get_card(tmp_path, rows[1]["card_id"])["player"] == "Reggie Jackson"

        catalogue.commit_review(tmp_path, review, (cols, rows))
        assert db.execute("SELECT * FROM touched").fetchall() == [("UPDATE", rows[1]["card_id"])]
        assert catalogue.revision(tmp_path) != before
        assert db.execute("SELECT player FROM cards WHERE seq=1").fetchone() == ("Corrected name",)
        assert db.execute("SELECT player FROM card_identifications JOIN card_scans USING (scan_id) "
                          "WHERE card_seq=1 ORDER BY id").fetchall() == [("Reggie Jackson",), ("Corrected name",)]
        version = catalogue.revision(tmp_path)
        catalogue.commit_review(tmp_path, lambda db: None, (cols, rows))
        assert catalogue.revision(tmp_path) == version
        assert db.execute("SELECT COUNT(*) FROM touched").fetchone() == (1,)
        removed = rows.pop(4)
        rows.append(dict(removed, card_id="new-card"))
        catalogue.write_catalogue(path, cols, rows, sync_csv=False)
        assert db.execute("SELECT * FROM touched").fetchall()[1:] == [
            ("DELETE", removed["card_id"]), ("INSERT", "new-card")]
    assert catalogue.read_catalogue(path) == (cols, rows)


def test_legacy_csv_is_imported_once_and_explicit_edits_preserve_omitted_data(tmp_path):
    from card_grading import interchange

    library = tmp_path / "cards"
    library.mkdir()
    path = library / "cards.csv"
    columns, rows = _sample_rows()
    _save_outside(path, columns, rows)
    assert capture.read_catalogue(path) == (columns, rows)
    revision = catalogue.revision(library)
    edits = [{"card_id": rows[0]["card_id"], "player": "Updated"}]
    _save_outside(path, ["card_id", "player"], edits)
    assert capture.read_catalogue(path) == (columns, rows)
    assert catalogue.snapshot_rows(library) == rows and catalogue.revision(library) == revision
    catalogue.upsert_card(library, {"card_id": rows[1]["card_id"], "triage": "keep"})
    rows[1]["triage"] = "keep"
    assert catalogue._read_csv_raw(path)[1] == edits
    args = ["--library", str(library)]
    interchange.main([*args, "import-cards", str(path)])
    changed = [rows[0] | edits[0], rows[1]]
    assert capture.read_catalogue(path) == (columns, changed)
    event, = activity.history(library)["items"]
    assert event["can_undo"] and event["count"] == 1
    export = tmp_path / "export"
    interchange.main([*args, "export", str(export)])
    assert catalogue._read_csv_raw(export / "cards.csv") == (columns, changed)
    with pytest.raises(SystemExit, match="already exists"):
        interchange.main([*args, "export", str(export)])
    _save_outside(path, ["card_id", "player"], 2 * edits)
    with pytest.raises(catalogue.CatalogueError, match="repeated"):
        catalogue.import_csv(library, path)
    activity.undo(app.CardApp(library), {"id": event["id"]})
    # Reverting an identity clears any quotes fetched since the edit.
    from card_grading import prices
    restored, saved = capture.read_catalogue(path)
    assert restored == [*columns, *prices.PRICE_COLUMNS]
    assert saved == [row | dict.fromkeys(prices.PRICE_COLUMNS, "") for row in rows]
    assert catalogue._read_csv_raw(path)[1] == 2 * edits


@pytest.mark.parametrize("invalid", [
    "card_id,player,player\nbox01-0001,a,b\n",
    "card_id,player\nbox01-0001\n",
    "card_id,player\nbox01-0001,a,b\n",
    'card_id,player\nbox01-0001,"unfinished',
])
def test_rejected_spreadsheet_leaves_cards_and_activity_unchanged(tmp_path, invalid):
    path = tmp_path / "cards.csv"
    columns, rows = _sample_rows()
    capture.write_catalogue(path, columns, rows)
    version = catalogue.revision(tmp_path)
    sheet = tmp_path / "import.csv"
    sheet.write_text(invalid)
    with pytest.raises(catalogue.CatalogueError):
        catalogue.import_csv(tmp_path, sheet)
    assert catalogue.revision(tmp_path) == version
    assert capture.read_catalogue(path) == (columns, rows)
    assert not activity.history(tmp_path)["items"]


def test_late_change_to_imported_spreadsheet_rolls_back_activity_and_history(tmp_path, monkeypatch):
    path = tmp_path / "cards.csv"
    columns, rows = _sample_rows()
    capture.write_catalogue(path, columns, rows)
    sheet = tmp_path / "edit.csv"
    sheet.write_text("card_id,player\nbox01-0001,Changed\n")
    version = catalogue.revision(tmp_path)
    old = catalogue.scan_history(tmp_path, rows[0]["card_id"])
    record = activity._event

    def change_source(*args, **kwargs):
        record(*args, **kwargs)
        sheet.write_text("card_id,player\nbox01-0001,Another\n")

    monkeypatch.setattr(activity, "_event", change_source)
    with pytest.raises(catalogue.CatalogueChanged, match="changed during import"):
        catalogue.import_csv(tmp_path, sheet)
    assert catalogue.revision(tmp_path) == version and not activity.history(tmp_path)["items"]
    assert capture.read_catalogue(path) == (columns, rows)
    assert catalogue.scan_history(tmp_path, rows[0]["card_id"]) == old


def test_switching_mirroring_on_cannot_revert_native_edits(tmp_path, monkeypatch):
    path = tmp_path / "cards.csv"
    columns, rows = _sample_rows()
    _save_outside(path, columns, rows)
    capture.read_catalogue(path)
    catalogue.upsert_card(tmp_path, {"card_id": rows[1]["card_id"], "player": "Corrected"})
    _save_outside(path, columns, rows[:1])
    monkeypatch.setenv("CARD_GRADING_CSV_MIRROR", "1")
    with pytest.raises(catalogue.CatalogueChanged, match="newer changes"):
        capture.read_catalogue(path)
    with pytest.raises(catalogue.CatalogueChanged, match="newer changes"):
        capture.write_catalogue(path, columns, rows)
    assert catalogue._read_csv_raw(path) == (columns, rows[:1])
    path.rename(tmp_path / "preserved.csv")
    columns, saved = capture.read_catalogue(path)
    assert [row["player"] for row in saved] == ["Nolan Ryan", "Corrected"]
    capture.write_catalogue(path, columns, saved)
    assert catalogue._read_csv_raw(path) == (columns, saved)
    saved[0]["player"] = "Recent"
    _save_outside(path, columns, saved)
    assert capture.read_catalogue(path) == (columns, saved)


def test_native_saves_and_backups_never_publish_a_source_mirror(tmp_path):
    library, dest = tmp_path / "library", tmp_path / "dest"
    dest.mkdir()
    path = library / "cards.csv"
    columns, rows = _sample_rows()
    capture.write_catalogue(path, columns, rows)
    assert not path.exists()
    backup.back_up(library, dest)
    assert not path.exists()
    assert catalogue._read_csv_raw(dest / "library" / "cards.csv") == (columns, rows)
    _save_outside(path, columns, rows[:1])
    _corrupt(library / "cards.db")
    with pytest.raises(catalogue.CatalogueError):
        capture.read_catalogue(path)
    assert not list(library.glob("cards.db.damaged-*"))


def test_native_histories_follow_the_physical_scan_and_only_changed_stages(tmp_path, capsys):
    import json

    from card_grading import app_cards, interchange

    path = tmp_path / "cards.csv"
    columns, rows = _sample_rows()
    rows[0].update(dpi="600", card_size="mini", scanned_at="then", front_file="a.jpg", back_file="b.jpg",
                   centering_worst="56", read_by="hand", ai_model="first", read_media_sha256="read",
                   front_backing_sha256="backing", measurement_revision="v1", feed_edge_ceilings="clear")
    capture.write_catalogue(path, columns, rows)
    with contextlib.closing(sqlite3.connect(tmp_path / "cards.db")) as db:
        first, = db.execute("SELECT scan_id FROM card_scans WHERE card_seq=0").fetchone()

        def counts():
            return [db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in
                    ("card_scans", "card_measurements", "card_identifications", "card_grades")]

        assert counts() == [2, 1, 2, 2]
        assert db.execute("SELECT dpi,card_size FROM card_scans WHERE scan_id=?", (first,)).fetchone() == (600, "mini")
        db.execute("CREATE TABLE edits (card TEXT)")
        db.execute("CREATE TRIGGER edited AFTER UPDATE ON cards BEGIN INSERT INTO edits VALUES (NEW.card_id); END")
        catalogue.upsert_card(tmp_path, {"card_id": rows[0]["card_id"], "own_grade": "7.5"})
        assert counts() == [2, 1, 2, 3]
        assert db.execute("SELECT * FROM edits").fetchall() == [(rows[0]["card_id"],)]
        assert catalogue.get_card(tmp_path, rows[1]["card_id"])["own_grade"] == ""
        columns, rows = capture.read_catalogue(path)
        assert rows[1]["own_grade"] == ""
        rows.reverse()
        capture.write_catalogue(path, columns, rows)
        assert counts() == [2, 1, 2, 3]
        assert db.execute("SELECT card_seq FROM card_scans WHERE scan_id=?", (first,)).fetchone() == (1,)
        rows[1]["centering_worst"] = ""
        rows[1]["triage"] = "pass"
        activity.commit(tmp_path, "Clear measurement", (columns, rows))
        assert counts() == [2, 2, 2, 3]
        assert db.execute("SELECT centering_worst FROM card_measurements ORDER BY id").fetchall() == [(56,), (None,)]
        catalogue.upsert_card(tmp_path, {"card_id": rows[1]["card_id"], "image_revision": "new", "ai_grade": "6"})
        assert counts() == [3, 3, 3, 4]
        assert db.execute("SELECT card_seq FROM card_scans WHERE scan_id=?", (first,)).fetchone() == (None,)
        assert db.execute("SELECT ai_grade,own_grade FROM card_grades WHERE scan_id=? ORDER BY id", (first,)
                          ).fetchall() == [(8, None), (8, 7.5)]
        interchange.main(["--library", str(tmp_path), "history", rows[1]["card_id"]])
        before, after = json.loads(capsys.readouterr().out)
        assert not before["current"] and after["current"]
        assert before["front_backing_sha256"] == "backing"
        assert before["identifications"][0]["read_media_sha256"] == "read"
        measurement = before["measurements"][0]
        assert set(app_cards.MEASURE_COLUMNS) - {"scan_grade"} <= measurement.keys()
        assert measurement["measurement_revision"] == "v1" and measurement["feed_edge_ceilings"] == "clear"
        assert before["measurements"][-1]["centering_worst"] is None
        assert after["grades"][-1]["ai_grade"] == 6 and after["identifications"][-1]["player"] == "Nolan Ryan"
        catalogue.delete_card(tmp_path, rows[1]["card_id"])
        assert db.execute("SELECT COUNT(*) FROM card_scans WHERE card_seq IS NOT NULL").fetchone() == (1,)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_existing_version_one_catalogue_gets_a_single_baseline_without_rewriting_rows(tmp_path):
    import json

    columns, rows = _sample_rows()
    path = tmp_path / "cards.db"
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.executescript(catalogue._SCHEMA_SQL)
        db.executemany("INSERT INTO meta VALUES (?, ?)", [("schema_version", "1"), ("revision", "old"),
                                                          ("columns_json", json.dumps(columns))])
        db.executemany("INSERT INTO cards (seq, card_id, data_json) VALUES (?, ?, ?)",
                       [(i, row["card_id"], json.dumps(row)) for i, row in enumerate(rows)])
        db.execute("CREATE TRIGGER guard BEFORE UPDATE ON cards BEGIN SELECT RAISE(ABORT, 'rewritten'); END")
    for _ in range(2):
        assert catalogue.read_catalogue(tmp_path / "cards.csv") == (columns, rows)
        assert catalogue.revision(tmp_path) == "old"
        assert catalogue.review_data(tmp_path, "SELECT COUNT(*) FROM card_scans") == [(2,)]
        assert catalogue.review_data(tmp_path, "SELECT COUNT(*) FROM card_identifications") == [(2,)]
        assert catalogue.review_data(tmp_path, "SELECT ai_grade FROM card_grades ORDER BY id") == [(8,), (9,)]
        assert catalogue.review_data(tmp_path, "SELECT COUNT(*) FROM card_measurements") == [(0,)]


def test_snapshot_reorders_and_repeated_ids_do_not_merge_physical_rows(tmp_path):
    path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    for target in (rows, rows[::-1], [rows[1], rows[0], rows[1]], rows[:1], [], rows):
        catalogue.write_catalogue(path, cols, target, sync_csv=False)
        assert catalogue.read_catalogue(path) == (cols, target)


@pytest.mark.usefixtures("csv_mirror")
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


@pytest.mark.usefixtures("csv_mirror")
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


@pytest.mark.usefixtures("csv_mirror")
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


@pytest.mark.parametrize("cards_alone", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_a_damaged_database_is_set_aside_and_made_anew(tmp_path: Path, cards_alone) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    if cards_alone:         # what the database says of itself can be read, and the cards cannot
        with contextlib.closing(sqlite3.connect(str(tmp_path / "cards.db"))) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            page, size = [conn.execute(query).fetchone()[0] for query in (
                "SELECT rootpage FROM sqlite_master WHERE name='cards'", "PRAGMA page_size")]
        with open(tmp_path / "cards.db", "r+b") as f:
            f.seek((page - 1) * size)
            f.write(b"damaged!" * (size // 8))
    else:
        _corrupt(tmp_path / "cards.db")

    # reading goes on from cards.csv, and the save that follows is not lost and does not fail
    assert capture.read_catalogue(csv_path) == (cols, rows)
    rows[0]["triage"] = "evaluate"
    capture.write_catalogue(csv_path, cols, rows)
    assert capture.read_catalogue(csv_path)[1][0]["triage"] == "evaluate"
    assert len(list(tmp_path.glob("cards.db.damaged-*"))) == 1
    with sqlite3.connect(str(tmp_path / "cards.db")) as conn:
        assert conn.execute("SELECT triage FROM cards WHERE card_id='box01-0001'").fetchone()[0] == "evaluate"


@pytest.mark.parametrize("length_first", [False, True])
@pytest.mark.usefixtures("csv_mirror")
def test_a_backup_that_is_being_copied_back_is_not_taken_for_a_damaged_database(tmp_path: Path, length_first) -> None:
    csv_path, db_path = tmp_path / "cards.csv", tmp_path / "cards.db"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    app.CardApp(tmp_path).update_card("box01-0001", {"note": "from grandpa"})
    _, rows = capture.read_catalogue(csv_path)
    whole = db_path.read_bytes()
    with open(db_path, "wb") as copying:   # as cp does; other programs give the file its length first
        if length_first:
            copying.truncate(len(whole))
        copying.write(whole[:len(whole) // 2])
        copying.flush()
        with pytest.raises(sqlite3.DatabaseError):
            activity.history(tmp_path)
        assert capture.read_catalogue(csv_path)[1] == rows
        rows[1]["triage"] = "pass"         # (a save meanwhile stays in the file, and is an edit from outside then)
        capture.write_catalogue(csv_path, list(rows[0]), rows)
        copying.write(whole[len(whole) // 2:])
    assert not list(tmp_path.glob("cards.db.damaged-*"))
    assert capture.read_catalogue(csv_path)[1] == rows
    assert [event["title"] for event in activity.history(tmp_path)["items"]] == [
        "Edited cards.csv outside the app", "Edited card"]

    # one whose end never came is made anew after a while
    db_path.write_bytes(whole[:len(whole) // 2])
    os.utime(db_path, (time.time() - catalogue.COPYING_SECONDS - 1,) * 2)
    assert [event["title"] for event in activity.history(tmp_path)["items"]] == ["Rebuilt the damaged card database"]
    assert capture.read_catalogue(csv_path)[1] == rows


@pytest.mark.parametrize("start, copying", [(b"\xff" * 100, False), (b"SQLite format 3\0" + b"\xff" * 84, True)],
                         ids=["no database", "no such length"])
def test_a_damaged_database_may_name_any_length(tmp_path: Path, monkeypatch, start, copying) -> None:
    """Linux refuses to go to a place beyond the largest file of its disk, where macOS goes without a word."""
    class Disk(io.FileIO):
        def seek(self, place, whence=os.SEEK_SET):
            if place > 1 << 44:
                raise OSError(errno.EINVAL, "Invalid argument")
            return super().seek(place, whence)

    path = tmp_path / "cards.db"
    path.write_bytes(start + bytes(8192))
    monkeypatch.setattr(catalogue, "open", lambda name, mode: io.BufferedReader(Disk(name)), raising=False)
    assert catalogue._being_copied(path) is copying


@pytest.mark.usefixtures("csv_mirror")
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


@pytest.mark.usefixtures("csv_mirror")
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


def _save_outside(csv_path: Path, cols: list[str], rows: list[dict], encoding: str = "utf-8", **how) -> None:
    """Save cards.csv as a spreadsheet does, which knows nothing of the app or of its lock."""
    with open(csv_path, "w", newline="", encoding=encoding) as f:
        writer = csv.DictWriter(f, fieldnames=cols, **how)
        writer.writeheader()
        writer.writerows(rows)
    st = csv_path.stat()
    os.utime(csv_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))


@pytest.mark.usefixtures("csv_mirror")
def test_an_edit_from_outside_is_listed_in_activity_and_can_be_undone(tmp_path: Path) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    third = dict(rows[1], card_id="box01-0003", player="Rickey Henderson")
    capture.write_catalogue(csv_path, cols, [*rows, third])

    # the spreadsheet was sorted and one of its lines was deleted, one was changed and one was added
    changed = dict(rows[0], ai_grade="3")
    added = dict(third, card_id="box01-0009", player="Added By Hand")
    _save_outside(csv_path, cols, [third, changed, added])

    # the cards stay in their order: the first scan of a card is the one that the others are copies of
    assert capture.read_catalogue(csv_path)[1] == [changed, third, added]
    (event,) = activity.history(tmp_path)["items"]
    assert event["title"] == "Edited cards.csv outside the app" and event["can_undo"]
    activity.undo(app.CardApp(tmp_path), {"id": event["id"]})
    assert capture.read_catalogue(csv_path)[1] == [*rows, third]   # (the line that was added is gone again)

    events = activity.history(tmp_path)["items"]
    _save_outside(csv_path, cols, [third, *rows[::-1]])   # it was sorted, and nothing else
    assert capture.read_catalogue(csv_path)[1] == [*rows, third]
    assert activity.history(tmp_path)["items"] == events


@pytest.mark.usefixtures("csv_mirror")
def test_a_card_that_comes_back_with_an_earlier_file_stands_in_its_place(tmp_path: Path) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    first = dict(rows[0], card_code="1981-FLEER-57-RYAN", same_as="", duplicate="")
    copy = dict(first, card_id="box01-0003", same_as="box01-0001", duplicate="copy")
    cards = [first, dict(rows[1], card_code="1981-FLEER-650-JACKSON", same_as="", duplicate=""), copy]
    capture.write_catalogue(csv_path, list(first), cards)
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    library = app.CardApp(tmp_path)
    library.delete_card("box01-0001")
    _save_outside(csv_path, list(first), cards)     # a spreadsheet still had it, or a backup was copied back

    assert [row["card_id"] for row in capture.read_catalogue(csv_path)[1]] == [row["card_id"] for row in cards]
    # behind its copy, it would pass for the copy, and the next correction would forget what was decided of the two
    library.update_card("box01-0002", {"player": "R. Jackson"})
    kept = catalogue.get_card(tmp_path, "box01-0003")
    assert (kept["same_as"], kept["duplicate"]) == ("box01-0001", "copy")


@pytest.mark.parametrize("spoil", [
    lambda data: b"",                                              # it was opened for writing just now
    lambda data: data.partition(b"\n")[0] + b"\n",                 # nothing but the names of the columns
    lambda data: data[:-20],                                       # half written
    lambda data: data.replace(b"card_id", b"Card", 1),             # another table
    lambda data: data.replace(b"Nolan", "Nol\u00e1n".encode("cp1252"), 1),
], ids=["empty", "no cards", "half", "no card_id", "not UTF-8"])
@pytest.mark.usefixtures("csv_mirror")
def test_a_file_that_is_no_finished_list_of_the_cards_does_not_replace_them(tmp_path: Path, spoil) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    spoiled = spoil(csv_path.read_bytes())
    csv_path.write_bytes(spoiled)

    for read in (lambda: capture.read_catalogue(csv_path), lambda: catalogue.count_cards(tmp_path)):
        with pytest.raises(catalogue.CatalogueError, match="Nothing was changed"):
            read()
    assert csv_path.read_bytes() == spoiled
    csv_path.unlink()                    # as the message says: the cards are in the database as they were
    assert capture.read_catalogue(csv_path) == (cols, rows)


@pytest.mark.parametrize("how", [dict(encoding="utf-8-sig"), dict(encoding="utf-8-sig", delimiter=";"),
                                 dict(delimiter="\t")], ids=["mark", "semicolons", "tabs"])
@pytest.mark.usefixtures("csv_mirror")
def test_a_file_as_a_spreadsheet_saves_it_reads_the_same(tmp_path: Path, how) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    rows[0]["player"] = "Nolan Ryan; \u201cThe Express\u201d, jr."
    _save_outside(csv_path, cols, [*rows, dict.fromkeys(cols, "")], **how)   # (with an empty line at its end)
    assert capture.read_catalogue(csv_path) == (cols, rows)


@pytest.mark.usefixtures("csv_mirror")
def test_rows_from_before_an_edit_outside_are_not_written_over_it(tmp_path: Path) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    scanned = dict(card_id="box01-0003", batch="box01", scanned_at="today")
    receipts = iter(["first", "second"])
    ways = {
        "9": lambda rows: capture.write_catalogue(csv_path, cols, rows),
        "8": lambda rows: catalogue.commit_review(tmp_path, lambda db: None, (cols, rows)),
        "7": lambda rows: catalogue.commit_upload(csv_path, cols, [*rows, scanned], next(receipts), [scanned]),
    }
    for grade, save in ways.items():
        columns, before = capture.read_catalogue(csv_path)
        _save_outside(csv_path, columns, [dict(row, triage=f"note {grade}") for row in before])
        outside = csv_path.read_bytes()
        with pytest.raises(catalogue.CatalogueChanged, match="try again"):
            save([dict(row, ai_grade=grade) for row in before])
        assert csv_path.read_bytes() == outside
        save([dict(row, ai_grade=grade) for row in capture.read_catalogue(csv_path)[1]])
        for row in capture.read_catalogue(csv_path)[1][:2]:
            assert (row["ai_grade"], row["triage"]) == (grade, f"note {grade}")
    assert catalogue.count_cards(tmp_path) == 3


@pytest.mark.usefixtures("csv_mirror")
def test_a_library_that_was_moved_was_not_edited(tmp_path: Path, monkeypatch) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    rows[0]["ai_grade"] = "10"
    capture.write_catalogue(csv_path, cols, rows)
    os.utime(csv_path, (1_700_000_000, 1_700_000_000))   # copied: the contents of the older file are the same
    assert capture.read_catalogue(csv_path)[1] == rows
    rows[1]["ai_grade"] = "4"
    capture.write_catalogue(csv_path, cols, rows)
    assert capture.read_catalogue(csv_path)[1] == rows
    assert not activity.history(tmp_path)["items"]


@pytest.mark.usefixtures("csv_mirror")
def test_a_library_of_an_earlier_version_that_was_moved_was_not_edited(tmp_path: Path, monkeypatch) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    with contextlib.closing(sqlite3.connect(tmp_path / "cards.db")) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key='csv_sha256'")
    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")   # so the file is behind the database from now on
    rows = capture.read_catalogue(csv_path)[1]
    rows[0]["ai_grade"] = "10"
    capture.write_catalogue(csv_path, cols, rows)
    os.utime(csv_path, (1_700_000_000, 1_700_000_000))
    assert capture.read_catalogue(csv_path)[1] == rows


@pytest.mark.usefixtures("csv_mirror")
def test_a_file_from_before_an_earlier_version_worked_on_is_an_edit(tmp_path: Path) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)
    before = csv_path.read_bytes()
    with contextlib.closing(sqlite3.connect(tmp_path / "cards.db")) as conn:
        noted = conn.execute("SELECT value FROM meta WHERE key='csv_sha256'").fetchone()
    # it saves the cards and the file, notes the time and size of that, and knows nothing of the hash
    capture.write_catalogue(csv_path, cols, [dict(rows[0], ai_grade="3"), rows[1]])
    with contextlib.closing(sqlite3.connect(tmp_path / "cards.db")) as conn, conn:
        conn.execute("UPDATE meta SET value=? WHERE key='csv_sha256'", noted)
    csv_path.write_bytes(before)   # and now the file is put back
    os.utime(csv_path, (1_700_000_000, 1_700_000_000))
    assert capture.read_catalogue(csv_path)[1] == rows
    assert activity.history(tmp_path)["items"][0]["title"] == "Edited cards.csv outside the app"


@pytest.mark.usefixtures("csv_mirror")
def test_an_edit_that_another_program_took_over_first_is_not_taken_over_again(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CARD_GRADING_NO_CSV_SYNC", "1")
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    catalogue.write_catalogue(csv_path, cols, rows, sync_csv=True)
    csv_path.write_text(csv_path.read_text().replace("Nolan Ryan", "Nolan Ryan Jr"))   # in a spreadsheet
    entered = []

    @contextlib.contextmanager
    def after_the_other_program(folder):
        columns, current = catalogue.read_catalogue(csv_path)
        assert current[0]["player"] == "Nolan Ryan Jr"
        current[1]["triage"] = "pass"            # it saved something of its own as well
        catalogue.write_catalogue(csv_path, columns, current)
        entered.append(folder)
        yield

    _, got = catalogue.read_catalogue(csv_path, lock_fn=after_the_other_program)
    assert entered == [tmp_path]
    assert (got[0]["player"], got[1]["triage"]) == ("Nolan Ryan Jr", "pass")


@pytest.mark.usefixtures("csv_mirror")
def test_saves_go_on_in_the_file_while_the_database_is_busy(tmp_path: Path, monkeypatch) -> None:
    csv_path = tmp_path / "cards.csv"
    cols, rows = _sample_rows()
    capture.write_catalogue(csv_path, cols, rows)

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(catalogue, "_replace_db_contents", locked)
        for grade in ("7", "6", "5"):        # (the app's own saves, which the database has not heard of)
            rows[1]["ai_grade"] = grade
            capture.write_catalogue(csv_path, cols, rows)
            assert capture.read_catalogue(csv_path)[1] == rows
    assert catalogue.get_card(tmp_path, "box01-0002")["ai_grade"] == "5"

    with monkeypatch.context() as patch:
        patch.setattr(catalogue, "_replace_db_contents", locked)
        for grade in ("4", "3"):             # nor do two in a row need a look at the file in between
            rows[1]["ai_grade"] = grade
            capture.write_catalogue(csv_path, cols, rows)
        # an edit from outside is what the next save goes on from
        csv_path.write_text(csv_path.read_text().replace("Nolan Ryan", "Nolan Ryan Jr"))
        columns, current = capture.read_catalogue(csv_path)
        current[1]["ai_grade"] = "2"
        capture.write_catalogue(csv_path, columns, current)
        # and one that nobody has read is not written over
        csv_path.write_text(csv_path.read_text().replace("Nolan Ryan Jr", "Lynn Nolan Ryan"))
        with pytest.raises(catalogue.CatalogueChanged):
            capture.write_catalogue(csv_path, columns, current)
    first, second = capture.read_catalogue(csv_path)[1]
    assert (first["player"], second["ai_grade"]) == ("Lynn Nolan Ryan", "2")


def _files(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_a_backup_holds_every_scan_of_the_library(tmp_path: Path) -> None:
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    capture.write_catalogue(library / "cards.csv", *_sample_rows())
    scans = ["images/box01/box01-0001_front.jpg", "originals/box01/box01-0001_front.jpg",
             "failed_scans/box01-20260101-120000-000000/page_0001.tif"]
    for name in scans:
        (library / name).parent.mkdir(parents=True, exist_ok=True)
        (library / name).write_bytes(name.encode())
    backup.back_up(library, copies)
    assert [(copies / "library" / name).read_bytes() for name in scans] == [name.encode() for name in scans]

    turned = scans[0].encode()[::-1]             # another image, of the same length
    (library / scans[0]).write_bytes(turned)
    backup.back_up(library, copies)
    assert (copies / "library" / scans[0]).read_bytes() == turned


def test_a_damaged_copy_never_takes_the_place_of_a_good_backup(tmp_path: Path, monkeypatch) -> None:
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    capture.write_catalogue(library / "cards.csv", *_sample_rows())
    backup.back_up(library, copies)
    good, copy = (copies / "library" / "cards.db").read_bytes(), catalogue.backup_database

    def damaged(source, target):
        copy(source, target)
        with contextlib.closing(sqlite3.connect(target)) as db:
            (size,), (page,) = db.execute("PRAGMA page_size").fetchone(), db.execute(
                "SELECT rootpage FROM sqlite_master WHERE type='table' AND name='activity'").fetchone()
        with open(target, "r+b") as file:        # in a table that says nothing of the cards
            file.seek((page - 1) * size)
            file.write(b"\xff" * size)

    def a_card_short(source, target):
        copy(source, target)
        with contextlib.closing(sqlite3.connect(target)) as db, db:
            db.execute("DELETE FROM cards WHERE card_id='box01-0002'")

    for bad in (damaged, a_card_short):
        monkeypatch.setattr(catalogue, "backup_database", bad)
        with pytest.raises((backup.BackupError, sqlite3.DatabaseError)):
            backup.back_up(library, copies)
        assert (copies / "library" / "cards.db").read_bytes() == good


def test_a_backup_is_not_written_over_by_another_library_of_the_same_name(tmp_path: Path) -> None:
    cols, rows = _sample_rows()
    mine, other = tmp_path / "mine" / "my_cards", tmp_path / "other" / "my_cards"
    copies = tmp_path / "copies"
    copies.mkdir()
    capture.write_catalogue(mine / "cards.csv", [*cols, "scanned_at"], [dict(r, scanned_at="Monday") for r in rows])
    # another box, whose cards have the same numbers
    capture.write_catalogue(other / "cards.csv", [*cols, "scanned_at"], [dict(r, scanned_at="Friday") for r in rows])
    (other / "images").mkdir()
    (other / "images" / "box01-0001_front.jpg").write_bytes(b"another card")
    backup.back_up(mine, copies)
    before = _files(copies)
    with pytest.raises(backup.BackupError, match="backup of another library"):
        backup.back_up(other, copies)
    assert _files(copies) == before

    # the library itself goes on being backed up, also when most of its cards are new
    more = [dict(rows[0], scanned_at="Monday"),
            *(dict(rows[1], card_id=f"box02-{number:04d}", scanned_at="Sunday") for number in range(9))]
    capture.write_catalogue(mine / "cards.csv", [*cols, "scanned_at"], more)
    backup.back_up(mine, copies)
    assert catalogue.count_cards(copies / "my_cards") == 10


def test_a_backup_that_was_worked_in_is_not_written_over(tmp_path: Path, monkeypatch) -> None:
    cols, rows = _sample_rows()
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    capture.write_catalogue(library / "cards.csv", cols, rows)
    backup.back_up(library, copies)
    copy = copies / "library"
    assert len(app.CardApp(copy).state()["cards"]) == 2   # it may be opened in the app
    backup.back_up(library, copies)

    # a backup that was cut off after it had kept the list of the cards changed nothing in the copy
    capture.write_catalogue(library / "cards.csv", cols, [dict(rows[0], ai_grade="5"), rows[1]])
    replace = os.replace

    def cut_off(source, target):
        if Path(target).parent == copy:
            raise OSError("the disk is gone")
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", cut_off)
        with pytest.raises(OSError, match="the disk is gone"):
            backup.back_up(library, copies)
    backup.back_up(library, copies)
    assert catalogue.get_card(copy, "box01-0001")["ai_grade"] == "5"

    app.CardApp(copy).update_card("box01-0002", {"note": "corrected in the copy"})
    app.CardApp(copy).delete_card("box01-0001")
    before = _files(copies)
    with pytest.raises(backup.BackupError, match=r"2 card\(s\) were changed in .*library itself"):
        backup.back_up(library, copies)
    assert _files(copies) == before
    # once the library has the same, nothing would be lost
    app.CardApp(library).update_card("box01-0002", {"note": "corrected in the copy"})
    app.CardApp(library).delete_card("box01-0001")
    backup.back_up(library, copies)


def test_a_backup_that_was_brought_back_as_the_library_is_brought_up_to_date(tmp_path: Path) -> None:
    cols, rows = _sample_rows()
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    capture.write_catalogue(library / "cards.csv", cols, rows)
    backup.back_up(library, copies)
    copy = copies / "library"
    app.CardApp(copy).update_card("box01-0002", {"note": "corrected in the copy"})
    app.CardApp(copy).delete_card("box01-0001")
    shutil.rmtree(library)
    shutil.copytree(copy, library)
    app.CardApp(library).update_card("box01-0002", {"note": "and once more in the library"})
    backup.back_up(library, copies)
    assert catalogue.get_card(copy, "box01-0002")["note"] == "and once more in the library"
    # what the app does by itself in a copy that is open, it does in the library as well
    columns, cards = capture.read_catalogue(copy / "cards.csv")
    activity.commit(copy, "Updated prices", ([*columns, "price_ungraded"], [cards[0] | {"price_ungraded": "3.00"}]),
                    kind="prices")
    backup.back_up(library, copies)

    # (a scan has no entry in Activity: the two folders may each have got a card of their own since)
    cards = capture.read_catalogue(library / "cards.csv")[1]
    for folder, scanned in ((copy, "2026-12-01T10:00:00"), (library, "2026-12-01T11:00:00")):
        added = dict(rows[0], card_id="box01-0003", scanned_at=scanned)
        capture.write_catalogue(folder / "cards.csv", [*cards[0], "scanned_at"], [*cards, added])
    with pytest.raises(backup.BackupError, match=r"1 card\(s\) were changed in .*library itself"):
        backup.back_up(library, copies)


def test_a_backup_is_made_of_what_an_earlier_version_took_from_a_spreadsheet(tmp_path: Path) -> None:
    cols, rows = _sample_rows()
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    # it kept a space after the name of a column, and took an empty line for a card
    odd = [dict(rows[0], **{"Paid ": "4"}), dict(rows[1], **{"Paid ": ""}), dict.fromkeys([*cols, "Paid "], "")]
    capture.write_catalogue(library / "cards.csv", [*cols, "Paid "], odd)
    for grade in ("7", "8"):
        backup.back_up(library, copies)
        assert catalogue.get_card(copies / "library", "box01-0001")["Paid "] == "4"
        capture.write_catalogue(library / "cards.csv", [*cols, "Paid "], [dict(odd[0], ai_grade=grade), *odd[1:]])


def test_a_backup_that_was_looked_at_can_be_brought_up_to_date(tmp_path: Path) -> None:
    cols, rows = _sample_rows()
    library, copies = tmp_path / "library", tmp_path / "copies"
    copies.mkdir()
    capture.write_catalogue(library / "cards.csv", cols, rows)
    backup.back_up(library, copies)
    copy = copies / "library"

    # a program that was ended while it had the copy open leaves SQLite's files beside it
    held = catalogue._connect(copy / "cards.db")
    held.execute("INSERT INTO meta VALUES ('looked', 'at')")
    left = {suffix: (copy / f"cards.db{suffix}").read_bytes() for suffix in ("-wal", "-shm")}
    with pytest.raises(backup.BackupError, match="Close the destination library"):   # it is open still
        backup.back_up(library, copies)
    held.close()
    for suffix, data in left.items():
        (copy / f"cards.db{suffix}").write_bytes(data)

    rows[0]["ai_grade"] = "2"
    capture.write_catalogue(library / "cards.csv", cols, rows)
    backup.back_up(library, copies)
    with contextlib.closing(sqlite3.connect(copy / "cards.db")) as conn:
        assert conn.execute("SELECT ai_grade FROM cards ORDER BY seq").fetchall() == [("2",), ("9",)]
