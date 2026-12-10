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
