"""Copy a card library to another folder, such as an external disk or a folder that syncs to the cloud.

USAGE:
    card-grading-backup --library ./my_cards --to /Volumes/Backup

The library goes to ``<to>/<name of the library>``. Only the files that are new or have changed
are copied, so running it again after a scan is quick. Nothing is ever removed from the backup,
and every run also keeps the catalogue as it is now under a name with the date and time
(``catalogues/cards-20260101-120000.csv``): the catalogue is the one file that is written over.
Two libraries whose folders have the same name need two folders to back up to: a backup that holds
none of the library's cards is taken for that of another one, and is left alone.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import os
import shutil
import sqlite3
import tempfile
import uuid
from pathlib import Path

from card_grading import catalogue as catalogue_store
from card_grading import pricedb
from card_grading.capture import CATALOGUE_FILE, FAILED_SCANS_DIR, LOCK_FILE, catalogue_lock, is_saved_scan

# what is not worth a place in the backup: it is made again from the rest
SKIPPED_FOLDERS = ("training_data",)


class BackupError(Exception):
    """The backup could not be made; the message says why."""


def _same(a: Path, b: Path) -> bool:
    if not b.is_file() or a.stat().st_size != b.stat().st_size:
        return False
    with a.open("rb") as left, b.open("rb") as right:
        while chunk := left.read(1024 * 1024):
            if chunk != right.read(len(chunk)):
                return False
    return True


def _verify(db: Path) -> None:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise BackupError(f"Snapshot verification failed for {db.name}")


def _scans(rows: list[dict]) -> set[tuple]:
    return {(row.get("card_id"), row.get("scanned_at")) for row in rows}


def _require_same_library(target: Path, rows: list[dict]) -> None:
    """Refuse to write over the backup of another library, whose folder has the same name."""
    if not catalogue_store.catalogue_exists(target):
        return
    try:
        there = _scans(catalogue_store.read_catalogue(target / CATALOGUE_FILE)[1])
    except (OSError, sqlite3.Error):
        return   # a backup that cannot be read is replaced by one that can
    if there and not there & _scans(rows):
        raise BackupError(f"{target} is the backup of another library: none of its {len(there)} card(s) is in this "
                          "one. Choose another folder")


def _require_closed(target: Path) -> None:
    """Refuse while an app has the backup open.

    SQLite keeps files beside a database while it is open. A program that was ended, or that only looked,
    leaves them behind: they are folded into the database here, which takes them away unless it is in use.
    """
    for name in (catalogue_store.CATALOGUE_DB_FILE, pricedb.DB_FILE):
        db = target / name
        beside = [target / (name + suffix) for suffix in catalogue_store.DB_TRANSIENT_SUFFIXES]
        if db.is_file() and any(path.exists() for path in beside):
            with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(db)) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if any(path.exists() for path in beside):
            raise BackupError(f"Close the destination library before replacing {name}")


def back_up(library: Path, destination: Path) -> tuple[int, int]:
    """Bring the backup of a library in ``destination`` up to date. Returns the files copied and the files in all."""
    library, destination = library.resolve(), destination.expanduser().resolve()
    if not catalogue_store.catalogue_exists(library):
        raise BackupError(f"{library} has no catalogue: there is nothing to back up")
    if not destination.is_dir():
        raise BackupError(f"Not a folder: {destination}")
    target = destination / library.name
    if target == library or library in target.parents or target in library.parents:
        raise BackupError("The backup has to go to a folder outside the library")

    target.mkdir(parents=True, exist_ok=True)
    copied = total = 0
    with catalogue_lock(library), catalogue_lock(target), tempfile.TemporaryDirectory(dir=target) as temp:
        stage = Path(temp)
        csv = library / CATALOGUE_FILE
        expected = catalogue_store.read_catalogue(csv)
        if not csv.exists():
            catalogue_store.export_csv(library)
        _require_closed(target)
        _require_same_library(target, expected[1])
        sources = sorted(library.rglob("*"))
        # the pages of a scan that runs are on their way into the library: in the backup they would stay for good
        passing = {folder for folder in library.glob(f"{FAILED_SCANS_DIR}/*") if not is_saved_scan(folder)}
        for source in sources:
            relative = source.relative_to(library)
            if (not source.is_file() or relative.parts[0] in SKIPPED_FOLDERS or source.parent in passing
                    or source.name.endswith((".tmp", ".swap", *catalogue_store.DB_TRANSIENT_SUFFIXES))
                    or source.name == LOCK_FILE
                    or relative in (Path(CATALOGUE_FILE), Path(catalogue_store.CATALOGUE_DB_FILE),
                                    Path(pricedb.DB_FILE))):
                continue
            copy = target / relative
            try:
                changed = not _same(source, copy)
                if changed:
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, stage / "copy")
            except FileNotFoundError:
                if source.exists():
                    raise
                continue   # removed just now: the pages of a scan that is in the library since
            total += 1
            if changed:
                os.replace(stage / "copy", copy)
                copied += 1

        # The CSV is generated from the frozen database, even when a stale mirror exists.
        db = stage / catalogue_store.CATALOGUE_DB_FILE
        catalogue_store.backup_database(library / db.name, db)
        _verify(db)
        snapshot = catalogue_store.export_csv(stage)
        if catalogue_store.read_catalogue(snapshot) != expected or catalogue_store._read_csv_raw(snapshot) != expected:
            raise BackupError("Restored catalogue differs from the live catalogue")
        price = stage / pricedb.DB_FILE
        if (library / price.name).is_file():
            pricedb.backup_database(library / price.name, price)
            _verify(price)
        _require_closed(target)
        archive = target / "catalogues"
        archive.mkdir(exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        shutil.copy2(snapshot, archive / f"cards-{stamp}-{uuid.uuid4().hex[:8]}.csv")
        for item in (price, snapshot):
            if item.exists():
                total += 1
                copied += int(not _same(item, target / item.name))
                os.replace(item, target / item.name)
        # The catalogue counts as one logical file including its CSV mirror.
        os.replace(db, target / db.name)
    return copied, total


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Copy a card library to another folder")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("--to", type=Path, required=True, help="Folder that the backup goes into")
    args = parser.parse_args(argv)
    try:
        copied, total = back_up(args.library, args.to)
    except (BackupError, OSError, sqlite3.Error) as error:
        raise SystemExit(str(error)) from error
    print(f"{copied} of {total} file(s) copied to {args.to / args.library.resolve().name}")


if __name__ == "__main__":
    main()
